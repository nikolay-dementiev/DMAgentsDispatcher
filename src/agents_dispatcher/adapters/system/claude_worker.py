"""The Claude Code worker adapter (PLAN-4 section 4).

It builds the command line and the environment, reads the installed version and reads the
`result` event that is the last line of the `--output-format stream-json` events; the same events
carry the tool calls, which `tool_stream` reads. The brief goes on standard input, never into the
argument array. The environment is built from scratch so nothing of the supervisor's shell leaks
into the worker; the proxy variables are set in both spellings and no proxy exemption is passed on.
"""

import json
import re
from pathlib import Path

from agents_dispatcher.adapters.system.private_folder import ensure_private_folder
from agents_dispatcher.adapters.system.tool_streams import ClaudeToolStream
from agents_dispatcher.application.errors import LaunchError, ProcessStartError
from agents_dispatcher.application.ports import (
    EgressEndpoint,
    ExecutionOutcome,
    PreparedWorkspace,
    ProcessSpec,
    ProcessStarter,
    ToolStream,
    WorkerCommand,
    WorkerInvocation,
    WorkerOutcome,
)
from agents_dispatcher.domain.routing import TaskMode
from agents_dispatcher.domain.views import bounded_text

DEFAULT_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
VERSION_TIMEOUT_S = 30
PRIVATE_MODE = 0o700
_VERSION = re.compile(r"^\s*(\d+(?:\.\d+)+)")
_FIXED_FLAGS = (
    "-p",
    "--safe-mode",
    "--strict-mcp-config",
    # No user, project or local settings: the owner's language, model and effort must not steer
    # a run, and a repository must not bring its own. The login is not a setting (measured).
    "--setting-sources",
    "",
)
# A read task keeps every other tool (a shell command still works); the file-editing ones are
# denied so the model does not waste turns on edits the outer profile would refuse anyway.
_READ_FLAGS = ("--disallowedTools", "Edit,Write,MultiEdit,NotebookEdit")
_TAIL_FLAGS = (
    "--no-session-persistence",
    "--output-format",
    "stream-json",
    "--verbose",  # the print mode refuses stream-json without it
    "--permission-mode",
    "bypassPermissions",
)


_TOKEN_FIELDS = (
    "inputTokens",
    "outputTokens",
    "cacheReadInputTokens",
    "cacheCreationInputTokens",
)


class ClaudeCodeWorker:
    """A `Worker` over the Claude Code command-line tool."""

    def __init__(  # noqa: PLR0913 - the account identity, the bound and the starter are separate facts
        self,
        executable: str,
        home: str,
        user: str,
        *,
        kept_bytes: int,
        starter: ProcessStarter,
        path: str = DEFAULT_PATH,
    ) -> None:
        """Keep the executable, the real home and user name and PATH.

        The home and user name are for the CLI's own login. `kept_bytes` bounds the raw output
        kept in a failure text (`public.summary_bytes`).
        """
        self._executable = executable
        self._kept_bytes = kept_bytes
        self._starter = starter
        self._home = home
        self._user = user
        self._path = path

    def cli_version(self) -> str:
        """Return the installed version; raise `RuntimeError` when it cannot be read."""
        try:
            completed = self._starter.run(
                ProcessSpec(
                    component="claude",
                    argv=(self._executable, "--version"),
                    timeout_s=VERSION_TIMEOUT_S,
                )
            )
        except ProcessStartError as error:
            message = f"cannot run {self._executable} --version: {error}"
            raise RuntimeError(message) from error
        stdout = completed.stdout.decode("utf-8", errors="replace")
        match = _VERSION.match(stdout)
        if completed.returncode != 0 or match is None:
            message = (
                f"cannot read the version of {self._executable}: "
                f"exit {completed.returncode}, output {stdout.strip()[:200]!r}"
            )
            raise RuntimeError(message)
        return match.group(1)

    def command(
        self,
        task: str,
        workspace: PreparedWorkspace,
        egress: EgressEndpoint,
        invocation: WorkerInvocation,
    ) -> WorkerCommand:
        """Build the command and prepare the files and folders it points at."""
        sandbox = Path(workspace.sandbox_dir)
        tmp = sandbox / "tmp"
        zdot = sandbox / "zdot"
        mcp_config = sandbox / "mcp-empty.json"
        for folder in (tmp, zdot):
            ensure_private_folder(folder, PRIVATE_MODE, LaunchError)
        mcp_config.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
        proxy = f"http://{egress.host}:{egress.port}"
        environment = {
            "HOME": self._home,
            "USER": self._user,
            "LOGNAME": self._user,
            "PATH": self._path,
            "TMPDIR": str(tmp),
            "CLAUDE_CODE_TMPDIR": str(tmp),
            "ZDOTDIR": str(zdot),
            "HTTPS_PROXY": proxy,
            "HTTP_PROXY": proxy,
            "https_proxy": proxy,
            "http_proxy": proxy,
        }
        argv = (
            self._executable,
            *_FIXED_FLAGS,
            "--model",
            invocation.model,
            "--effort",
            invocation.effort,
            *(_READ_FLAGS if invocation.mode is TaskMode.READ else ()),
            "--mcp-config",
            str(mcp_config),
            *_TAIL_FLAGS,
        )
        return WorkerCommand(
            argv=argv, environment=environment, stdin=task, cwd=workspace.worktree_dir
        )

    def tool_stream(self) -> ToolStream | None:
        """Return a fresh reader of the `stream-json` events."""
        return ClaudeToolStream()

    def parse(self, outcome: ExecutionOutcome) -> WorkerOutcome:
        """Read the last `result` event; anything but a clean success is a failure with its text."""
        raw = outcome.stdout.strip()
        kept = bounded_text(raw, self._kept_bytes)
        events = _events_of(raw)
        if not events:
            return WorkerOutcome(
                succeeded=False, result_text=f"the worker printed no JSON result: {kept}"
            )
        results = [event for event in events if event.get("type") == "result"]
        body = results[-1] if results else None
        if body is None or "is_error" not in body or "result" not in body:
            return WorkerOutcome(
                succeeded=False,
                result_text=f"the worker printed an unexpected result: {kept}",
            )
        text = str(body["result"])
        model = _model_of(body)
        if outcome.exit_status != 0:
            status = f"the worker exited with status {outcome.exit_status}"
            return WorkerOutcome(succeeded=False, result_text=f"{status}: {text}", model=model)
        return WorkerOutcome(succeeded=body["is_error"] is False, result_text=text, model=model)


def _events_of(raw: str) -> list[dict[str, object]]:
    """Return the JSON objects among the lines of the output; other lines are not events."""
    events: list[dict[str, object]] = []
    for line in raw.splitlines():
        try:
            value = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(value, dict):
            events.append(value)
    return events


def _model_of(body: dict[str, object]) -> str | None:
    """Return the model that did most of the work, from the result's `modelUsage` object.

    `modelUsage` maps each model name to its usage (observed in a real Claude Code result); when
    several models answered, the one with the most tokens names the run.
    """
    usage = body.get("modelUsage")
    if not isinstance(usage, dict):
        return None
    counted = {
        name: _tokens(entry) for name, entry in usage.items() if isinstance(entry, dict) and name
    }
    return max(counted, key=lambda name: counted[name]) if counted else None


def _tokens(entry: dict[str, object]) -> int:
    """Return all token counts of one `modelUsage` entry; anything else counts as 0.

    The four fields are the ones an observed result carries: `inputTokens`, `outputTokens`,
    `cacheReadInputTokens` and `cacheCreationInputTokens`. Cache reads and writes are most of a
    long run, so leaving them out would name the model that merely typed the most.
    """
    total = 0
    for key in _TOKEN_FIELDS:
        value = entry.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            total += value
    return total
