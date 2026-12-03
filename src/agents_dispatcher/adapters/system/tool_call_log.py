"""The work-log records of the tool calls a worker made, read from its event stream.

The detail of a call (a command line, a path) and its output can hold secrets and can be long, so
both are redacted first and then cut; the output is also written by its whole size and hash.
"""

from collections.abc import Sequence

from agents_dispatcher.adapters.system.log_excerpt import (
    compile_patterns,
    excerpt_of,
    result_of_output,
)
from agents_dispatcher.adapters.system.log_record import RecordKind, RecordLevel
from agents_dispatcher.adapters.system.work_log import WorkLog
from agents_dispatcher.application.ports import ToolCall
from agents_dispatcher.domain.run import RunId

COMPONENT = "worker"


class WorkToolCallLog:
    """Implements `ToolCallLog` over the work log."""

    def __init__(
        self, work_log: WorkLog, *, excerpt_bytes: int, redaction_patterns: Sequence[str]
    ) -> None:
        """Keep the log, the bound of a written text and the compiled redaction patterns."""
        self._log = work_log
        self._excerpt_bytes = excerpt_bytes
        self._patterns = compile_patterns(redaction_patterns)

    def record(self, run_id: RunId, call: ToolCall) -> None:
        """Write one record for a call; a failure to write raises `WorkLogError`."""
        self._log.write(
            RecordKind.TOOL_CALL,
            RecordLevel.WARNING if call.failed else RecordLevel.INFO,
            COMPONENT,
            "tool.call",
            run_id=run_id.value,
            data={
                "name": excerpt_of(call.name, self._excerpt_bytes, self._patterns),
                "detail": excerpt_of(call.detail, self._excerpt_bytes, self._patterns),
                "failed": call.failed,
            },
            result=result_of_output(
                exit_code=call.exit_code,
                signal=None,
                duration_s=None,
                output=call.output.encode("utf-8"),
                excerpt_bytes=self._excerpt_bytes,
                patterns=self._patterns,
            ),
        )

    def unavailable(self, run_id: RunId, worker: str, reason: str) -> None:
        """Write that the calls of this worker cannot be read, and why."""
        self._log.write(
            RecordKind.OBSERVATION,
            RecordLevel.INFO,
            COMPONENT,
            "worker.tools_unavailable",
            run_id=run_id.value,
            data={"worker": worker, "reason": reason},
        )
