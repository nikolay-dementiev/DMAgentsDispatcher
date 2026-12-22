"""Which reply an answer makes: the one place that decides `ok`, for every front end."""

from agents_dispatcher.application.quarantine_resolution import STILL_HELD
from agents_dispatcher.application.reply import (
    AttentionItem,
    Failure,
    Notice,
    Payload,
    Reply,
    Result,
    Success,
)
from agents_dispatcher.domain.run import TerminalReason

RUN_WITHOUT_REASON = "RUN_WITHOUT_REASON"
QUARANTINE_FOLLOW_UP = "QUARANTINE_FOLLOW_UP"

# A warning with one of these says that what the call reports is not clean.
_UNCLEAN = frozenset({RUN_WITHOUT_REASON, QUARANTINE_FOLLOW_UP})
_COMPLETED = TerminalReason.COMPLETED.name
_STILL_HELD = frozenset(outcome.value for outcome in STILL_HELD)


def reply_to(
    operation: str | None,
    result: Result[Payload],
    warnings: tuple[Notice, ...] = (),
    attention: tuple[AttentionItem, ...] | None = None,
) -> Reply:
    """Return the reply of an operation: its result, its warnings and whether all went well."""
    ok = False
    if isinstance(result, Success):
        warnings = (*warnings, *_own_warnings(operation, result.payload))
        unclean = not _still_held(result.payload) and any(
            notice.code in _UNCLEAN for notice in warnings
        )
        ok = _completed(operation, result.payload) and not unclean
    return Reply(operation, ok, result, warnings, attention)


def is_failure(result: Result[Payload]) -> bool:
    """Say whether the call did not do what was asked."""
    return isinstance(result, Failure)


def _still_held(payload: Payload) -> bool:
    """Say whether a resolution left its run held: that is pending, whatever was noted."""
    return payload.get("outcome") in _STILL_HELD


def _ended_status(operation: str | None, payload: Payload) -> Payload | None:
    """Return the run of a wait that reports a finished run, or None."""
    if operation != "wait" or payload.get("completion") != "READY":
        return None
    status = payload.get("status")
    run = status.get("run") if isinstance(status, dict) else None
    return run if isinstance(run, dict) else None


def _own_warnings(operation: str | None, payload: Payload) -> tuple[Notice, ...]:
    """Return the warnings the answer itself calls for."""
    run = _ended_status(operation, payload)
    if run is None or run.get("reason") is not None:
        return ()
    message = f"run {run.get('run_id')} has no reason"
    return (Notice(RUN_WITHOUT_REASON, message),)


def _completed(operation: str | None, payload: Payload) -> bool:
    """Say whether a finished run the answer is about completed; True when it is about none."""
    run = _ended_status(operation, payload)
    if run is not None:
        return run.get("reason") in (None, _COMPLETED)
    if operation in {"report", "run"} and "terminal_reason" in payload:
        return payload["terminal_reason"] == _COMPLETED
    return True
