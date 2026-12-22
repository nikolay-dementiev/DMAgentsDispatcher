"""The tool endpoint: arguments in, the same public objects the command line prints out."""

from collections.abc import Callable, Mapping
from dataclasses import replace

from agents_dispatcher.application.attention import AttentionReader
from agents_dispatcher.application.call_warnings import CallWarnings
from agents_dispatcher.application.errors import (
    NoProviderEligibleError,
    ReportUnavailableError,
    StartFailedAfterAcceptError,
)
from agents_dispatcher.application.failures import describe
from agents_dispatcher.application.log_read import LogReading, parse_instant
from agents_dispatcher.application.public_views import (
    log_answer,
    recommendation_answer,
    rejection_payload,
    report_answer,
    started_answer,
    status_answer,
    stop_answer,
    wait_answer,
)
from agents_dispatcher.application.reply import RejectedError, RunError, Success
from agents_dispatcher.application.schema_check import check
from agents_dispatcher.application.services import Services
from agents_dispatcher.application.tool_outcome import ToolOutcome, error_outcome, failed
from agents_dispatcher.application.tool_schemas import INVALID_ARGUMENT, tool_definitions
from agents_dispatcher.domain.routing import Recommendation
from agents_dispatcher.domain.run import RunId, TaskSpec

Arguments = Mapping[str, object]
Handler = Callable[[Arguments, Callable[[], bool]], ToolOutcome]


class ServicesToolEndpoint:
    """Runs the seven tools over the use cases."""

    def __init__(  # noqa: PLR0913 - the collaborators every tool call needs
        self,
        *,
        services: Services,
        wait_max_s: float,
        parse_json: Callable[[str], object],
        log_reading: LogReading,
        warnings: CallWarnings | None = None,
        attention: AttentionReader | None = None,
    ) -> None:
        """Keep the use cases, the wait bound, the parser of stored reports and the log reader."""
        self._services = services
        self._warnings = warnings
        self._attention = attention
        self._log_reading = log_reading
        self._wait_max_s = wait_max_s
        self._parse_json = parse_json
        self._tools = tool_definitions(wait_max_s)
        self._input_schemas = {str(tool["name"]): tool["inputSchema"] for tool in self._tools}
        self._handlers: dict[str, Handler] = {
            "route": self._route,
            "start": self._start,
            "status": self._status,
            "wait": self._wait,
            "stop": self._stop,
            "report": self._report,
            "log": self._log,
        }

    def tools(self) -> list[dict[str, object]]:
        """Return the tool definitions."""
        return self._tools

    def call(self, name: str, arguments: object, cancelled: Callable[[], bool]) -> ToolOutcome:
        """Run one tool; every failure comes back as an error outcome."""
        handler = self._handlers.get(name)
        if handler is None:  # the name is foreign text, so no operation is told
            return error_outcome(INVALID_ARGUMENT, f"unknown tool {name!r}")
        if self._warnings is not None:
            self._warnings.begin()
        outcome = self._answer(name, handler, arguments, cancelled)
        told = self._warnings.taken() if self._warnings is not None else ()
        items, noticed = self._attention.read() if self._attention is not None else (None, ())
        return replace(outcome, operation=name, warnings=(*told, *noticed), attention=items)

    def _answer(
        self, name: str, handler: Handler, arguments: object, cancelled: Callable[[], bool]
    ) -> ToolOutcome:
        """Check the arguments and run the tool."""
        invalid = self._invalid(name, arguments)
        if invalid is not None:
            return invalid
        try:
            return handler(arguments, cancelled)  # type: ignore[arg-type]
        except NoProviderEligibleError as error:
            failure = describe(error)
            rejection = rejection_payload(error.rejected)
            return failed(RejectedError(failure.code, failure.text, rejection))
        except StartFailedAfterAcceptError as error:
            return _failure_outcome(error.cause, error.run_id)
        except Exception as error:  # noqa: BLE001 - every failure becomes an error outcome
            return _failure_outcome(error)

    def _invalid(self, name: str, arguments: object) -> ToolOutcome | None:
        """Return the error for arguments that break the tool's input schema, else None."""
        if not isinstance(arguments, dict):
            return error_outcome(INVALID_ARGUMENT, "the arguments must be a JSON object")
        violation = check(self._input_schemas[name], arguments)  # type: ignore[arg-type]
        if violation is None:
            return None
        text = violation.message
        if name == "wait" and violation.path == "timeout_s" and violation.keyword == "maximum":
            text = f"{text}; the bound is the setting mcp.wait_max_s"
        return error_outcome(INVALID_ARGUMENT, text)

    def _spec(self, arguments: Arguments, *, provider: str | None) -> TaskSpec:
        """Build the task specification of a submission."""
        return TaskSpec(
            repo=str(arguments["repo"]),
            task=str(arguments["task"]),
            hard_s=_float(arguments.get("hard_s")),
            memory_bytes=_int(arguments.get("memory_bytes")),
            task_type=_optional_text(arguments.get("task_type")),
            provider=provider,
        )

    def _submit(self, spec: TaskSpec, cancelled: Callable[[], bool]) -> ToolOutcome:
        """Start a run, or return the recommendation; a cancellation before the commit stops it."""
        result = self._services.start.start(spec, cancelled)
        if isinstance(result, Recommendation):
            return ToolOutcome(Success(recommendation_answer(result)))
        return ToolOutcome(Success(started_answer(result)))

    def _route(self, arguments: Arguments, cancelled: Callable[[], bool]) -> ToolOutcome:
        """Submit a task to the task type's chain."""
        return self._submit(self._spec(arguments, provider=None), cancelled)

    def _start(self, arguments: Arguments, cancelled: Callable[[], bool]) -> ToolOutcome:
        """Submit a task to one provider."""
        spec = self._spec(arguments, provider=str(arguments["provider"]))
        return self._submit(spec, cancelled)

    def _status(self, arguments: Arguments, _cancelled: Callable[[], bool]) -> ToolOutcome:
        """Show a run."""
        view = self._services.status.status(RunId(str(arguments["run_id"])))
        return ToolOutcome(Success(status_answer(view)))

    def _wait(self, arguments: Arguments, cancelled: Callable[[], bool]) -> ToolOutcome:
        """Wait for a run; the caller's cancellation ends the wait early."""
        timeout = _float(arguments.get("timeout_s"))
        result = self._services.wait.wait(
            RunId(str(arguments["run_id"])),
            self._wait_max_s if timeout is None else timeout,
            cancelled,
        )
        return ToolOutcome(Success(wait_answer(result)))

    def _stop(self, arguments: Arguments, _cancelled: Callable[[], bool]) -> ToolOutcome:
        """Ask a run to stop."""
        receipt = self._services.stop.stop(
            RunId(str(arguments["run_id"])), str(arguments["reason"])
        )
        return ToolOutcome(Success(stop_answer(receipt)))

    def _report(self, arguments: Arguments, _cancelled: Callable[[], bool]) -> ToolOutcome:
        """Return the stored report."""
        result = self._services.report.report(RunId(str(arguments["run_id"])))
        try:
            answer = report_answer(result, self._parse_json)
        except (ValueError, TypeError) as error:
            message = f"the stored report cannot be read: {error}"
            raise ReportUnavailableError(message) from error
        return ToolOutcome(Success(answer))

    def _log(self, arguments: Arguments, cancelled: Callable[[], bool]) -> ToolOutcome:
        """Read the work log: the object `agentsd log` prints, for the same question."""
        text = _optional_text(arguments.get("run_id"))
        since = _optional_text(arguments.get("since"))
        until = _optional_text(arguments.get("until"))
        result = self._log_reading.read(
            run_id=None if text is None else RunId(text),
            since=None if since is None else parse_instant(since),
            until=None if until is None else parse_instant(until),
            component=_optional_text(arguments.get("component")),
            limit=_int(arguments.get("limit")),
            cancelled=cancelled,
        )
        return ToolOutcome(Success(log_answer(result, text)))


def _failure_outcome(error: Exception, run_id: RunId | None = None) -> ToolOutcome:
    """Return the outcome of a failure; `run_id` names the run the failure left behind."""
    if isinstance(error, ValueError):  # an argument a use case refused
        code, message = INVALID_ARGUMENT, str(error)
    else:
        failure = describe(error)
        code, message = failure.code, failure.text
    if run_id is None:
        return error_outcome(code, message)
    return failed(RunError(code, message, run_id.value))


def _float(value: object) -> float | None:
    """Return a number argument as a float, or None when absent."""
    if value is None:
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except OverflowError as error:
        message = "a number is too large"
        raise ValueError(message) from error


def _int(value: object) -> int | None:
    """Return an integer argument, or None when absent."""
    return None if value is None else int(value)  # type: ignore[call-overload]


def _optional_text(value: object) -> str | None:
    """Return a text argument, or None when absent."""
    return None if value is None else str(value)
