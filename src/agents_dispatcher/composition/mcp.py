"""Composition root of `agentsd mcp serve`: settings are read once, then the server runs.

The settings are read when the server starts and never again: a changed settings file takes
effect the next time the server is started by its client.
"""

import json
import sys
import threading
import time
from collections.abc import Callable, Sequence
from typing import TextIO

from agents_dispatcher.adapters.system.decision_log import FileMcpLog
from agents_dispatcher.adapters.system.mcp_lanes import ThreadLanes
from agents_dispatcher.adapters.system.mcp_stdio import FdInput, FdOutput
from agents_dispatcher.adapters.system.package_version import PackageMetadataVersionSource
from agents_dispatcher.adapters.system.settings_loader import account_home_dir
from agents_dispatcher.adapters.system.stdio_claim import ShutdownSignals, claim_stdio
from agents_dispatcher.adapters.system.work_log import work_log_for
from agents_dispatcher.application.attention import AttentionReader
from agents_dispatcher.application.call_warnings import CallWarnings
from agents_dispatcher.application.errors import DecisionLogError, WorkLogError
from agents_dispatcher.application.log_read import LogReading
from agents_dispatcher.application.services import Services
from agents_dispatcher.application.settings import McpSettings, Settings
from agents_dispatcher.application.tool_endpoint import ServicesToolEndpoint
from agents_dispatcher.application.tool_outcome import ToolOutcome
from agents_dispatcher.composition.log_reading import build_log_reading
from agents_dispatcher.composition.retention import apply_account_retention
from agents_dispatcher.composition.wiring import load_account_settings
from agents_dispatcher.interfaces.mcp.framing import FrameLimits
from agents_dispatcher.interfaces.mcp.ports import McpEventLog, ToolEndpoint
from agents_dispatcher.interfaces.mcp.server import ServerLimits
from agents_dispatcher.interfaces.mcp.stream_transport import StreamTransport, Timings

EXIT_FAILURE = 1
EXIT_INVALID_INPUT = 2
# Room for the protocol answers (errors, pings) that are queued beside the largest tool answers.
OUTBOX_HEADROOM_BYTES = 1_048_576
POLL_S = 0.05
RETAINED_TOOLS = frozenset({"start"})


class RetainingEndpoint:
    """Applies the retention pass before a tool that starts a run, then runs the tool.

    A start is the one call that makes the log grow for a long time; the other tools add no run.
    """

    def __init__(self, inner: ToolEndpoint, retain: Callable[[], None]) -> None:
        """Keep the wrapped endpoint and the pass."""
        self._inner = inner
        self._retain = retain

    def tools(self) -> Sequence[dict[str, object]]:
        """Return the tool descriptions of the wrapped endpoint."""
        return self._inner.tools()

    def call(self, name: str, arguments: object, cancelled: Callable[[], bool]) -> ToolOutcome:
        """Apply the pass for a start, then run the tool."""
        if name in RETAINED_TOOLS:
            self._retain()
        return self._inner.call(name, arguments, cancelled)


def serve_account(
    build_services: Callable[[], Services],
    stderr: TextIO = sys.stderr,
    *,
    warnings: CallWarnings,
    attention: Callable[[Settings], AttentionReader],
) -> int:
    """Serve the real account over standard input and output; return the exit code.

    `build_services` wires the use cases; it runs after the standard streams are claimed, so
    nothing it prints can reach the client. `attention` builds its reader over the settings the
    server starts with, so it reads the store the use cases write to.
    """
    settings = load_account_settings(account_home_dir())
    if settings.mcp.transport != "own":
        stderr.write(
            "agentsd: error: mcp.transport is set to "
            f"{settings.mcp.transport!r}, which needs the optional 'mcp-sdk' extra; "
            'this build serves only the own transport (mcp.transport = "own")\n'
        )
        return EXIT_INVALID_INPUT
    version = PackageMetadataVersionSource().installed_version()
    if version is None:
        stderr.write(
            "agentsd: error: the package metadata is not installed, so the server cannot "
            "report its version; reinstall the package\n"
        )
        return EXIT_FAILURE
    stdio = claim_stdio()
    shutdown = threading.Event()
    with ShutdownSignals(shutdown):
        fail_closed = settings.logging_failure_policy == "fail_closed"
        mcp_log = FileMcpLog(
            work_log_for(settings, caller="mcp"),
            lambda text: _show(stderr, text),
            on_failure=shutdown.set if fail_closed else None,
        )
        _retain(settings, mcp_log, stderr)
        code = serve(
            settings,
            build_services(),
            build_log_reading(settings, answer_bytes=settings.mcp.log_answer_bytes),
            version=version,
            input_fd=stdio.in_fd,
            output_fd=stdio.out_fd,
            log=mcp_log,
            shutdown=shutdown,
            retain=lambda: _retain(settings, mcp_log, stderr),
            warnings=warnings,
            attention=attention(settings),
        )
        if fail_closed and mcp_log.failed:
            stderr.write(
                f"agentsd: error: LOG_UNAVAILABLE: the work log in {settings.logging_directory} "
                "could not be written, so the server stopped (logging.failure_policy is "
                "fail_closed)\n"
            )
            return EXIT_FAILURE
    if code != 0:
        stderr.write(
            f"agentsd: error: the MCP server ended abnormally; see the work log in "
            f"{settings.logging_directory} for the reason\n"
        )
    return code


def _retain(settings: Settings, mcp_log: FileMcpLog, stderr: TextIO) -> None:
    """Apply the retention pass; a fault is shown on standard error and never stops a start."""
    try:
        apply_account_retention(settings, work_log_for(settings, caller="mcp"))
    except (DecisionLogError, WorkLogError, OSError) as error:
        message = f"the log retention pass failed: {error}"
        _show(stderr, message)
        mcp_log.record("RETENTION_FAILED", f"error={type(error).__name__}")


def _show(stderr: TextIO, text: str) -> None:
    """Show a warning of the server itself on standard error."""
    stderr.write(f"agentsd: {text}\n")


def serve(  # noqa: PLR0913 - the facts of one server: settings, use cases, descriptors, log, signal
    settings: Settings,
    services: Services,
    log_reading: LogReading,
    *,
    version: str,
    input_fd: int,
    output_fd: int,
    log: McpEventLog,
    shutdown: threading.Event,
    retain: Callable[[], None],
    warnings: CallWarnings,
    attention: AttentionReader,
) -> int:
    """Serve over two descriptors until the input ends or `shutdown` is set."""
    mcp = settings.mcp
    lanes = ThreadLanes(
        control_workers=mcp.control_workers,
        control_queue=mcp.control_queue,
        normal_workers=mcp.normal_workers,
        normal_queue=mcp.normal_queue,
        on_job_error=lambda error: log.record("JOB_FAILED", f"error={type(error).__name__}"),
    )
    transport = StreamTransport(
        input=FdInput(input_fd),
        output=FdOutput(output_fd),
        lanes=lanes,
        limits=_limits(mcp),
        timings=_timings(mcp),
        log=log,
        server_version=version,
        outbox_bytes=_outbox_bytes(mcp),
        priority_burst=mcp.priority_burst,
        clock=time.monotonic,
    )
    endpoint = ServicesToolEndpoint(
        services=services,
        wait_max_s=mcp.wait_max_s,
        parse_json=json.loads,
        log_reading=log_reading,
        warnings=warnings,
        attention=attention,
    )
    return transport.serve(RetainingEndpoint(endpoint, retain), shutdown)


def _limits(mcp: McpSettings) -> ServerLimits:
    """Return the bounds the server enforces."""
    return ServerLimits(
        frame=FrameLimits(
            in_bytes=mcp.frame_in_bytes,
            depth=mcp.frame_depth,
            nodes=mcp.frame_nodes,
            numeric_token_bytes=mcp.numeric_token_bytes,
        ),
        string_bytes=mcp.string_bytes,
        ids_maximum=mcp.ids_maximum,
        aggregate_bytes=mcp.aggregate_bytes,
        out_bytes=mcp.frame_out_bytes,
    )


def _timings(mcp: McpSettings) -> Timings:
    """Return the clocks of the transport loop."""
    return Timings(
        initialize_timeout_s=mcp.initialize_timeout_s,
        partial_frame_timeout_s=mcp.partial_frame_timeout_s,
        write_timeout_s=mcp.write_timeout_s,
        shutdown_drain_s=mcp.shutdown_drain_s,
        shutdown_total_s=mcp.shutdown_total_s,
        poll_s=POLL_S,
    )


def _outbox_bytes(mcp: McpSettings) -> int:
    """Return the bound of queued output: every admitted call may answer with a full frame."""
    admitted = mcp.control_workers + mcp.control_queue + mcp.normal_workers + mcp.normal_queue
    return mcp.frame_out_bytes * admitted + OUTBOX_HEADROOM_BYTES
