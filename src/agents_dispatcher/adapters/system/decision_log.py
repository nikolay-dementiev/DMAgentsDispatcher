"""The SDK's own events as work-log records: decisions, account looks, MCP events, notes.

A decision without a run has no run file, so every decision goes to the daily file, before
anything is created. The brief of a task is never written. A record that cannot be written is an
error the caller sees; the MCP log alone shows it and goes on, so the server does not die of it.
"""

import threading
from collections.abc import Callable, Sequence
from typing import Protocol

from agents_dispatcher.adapters.system.log_record import RecordKind, RecordLevel
from agents_dispatcher.application.errors import DecisionLogError, WorkLogError
from agents_dispatcher.application.ports import Sighting, SignalResult
from agents_dispatcher.domain.attribution import Refusal
from agents_dispatcher.domain.process import ProcessKey
from agents_dispatcher.domain.routing import (
    Decision,
    Evaluation,
    Recommendation,
    ResolvedTask,
    RouteMode,
    Started,
)
from agents_dispatcher.domain.run import RunId


class RecordWriter(Protocol):
    """What these logs need of the work log: write one record."""

    def write(  # noqa: PLR0913 - the parts of a record are what the format names
        self,
        kind: RecordKind,
        level: RecordLevel,
        component: str,
        action: str,
        *,
        run_id: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        data: dict[str, object] | None = None,
    ) -> None:
        """Write one record; raise `WorkLogError` when it cannot be written."""
        ...


def write_record(  # noqa: PLR0913 - the parts of a record are what the format names
    log: RecordWriter,
    kind: RecordKind,
    level: RecordLevel,
    component: str,
    action: str,
    *,
    run_id: str | None = None,
    provider: str | None = None,
    data: dict[str, object] | None = None,
) -> None:
    """Write a record; a failure becomes the `DecisionLogError` the callers already handle."""
    try:
        log.write(kind, level, component, action, run_id=run_id, provider=provider, data=data)
    except WorkLogError as error:
        raise DecisionLogError(str(error)) from error


def _kind(decision: Decision) -> str:
    """Return the word that names the kind of decision."""
    if isinstance(decision, Started):
        return "STARTED"
    if isinstance(decision, Recommendation):
        return "RECOMMENDATION"
    return "REJECTED"


def _link(evaluation: Evaluation) -> dict[str, object]:
    """Return one evaluated link: its provider, disposition and the codes that refused it."""
    return {
        "provider": evaluation.provider,
        "disposition": evaluation.disposition.value,
        "codes": [problem.code.value for problem in evaluation.problems],
    }


def _evaluations(decision: Decision) -> tuple[Evaluation, ...]:
    """Return every link the decision evaluated, in chain order."""
    if isinstance(decision, Started):
        return decision.evaluations
    if isinstance(decision, Recommendation):
        return decision.refusals
    return decision.context


class FileDecisionLog:
    """Writes one record per routing decision."""

    def __init__(self, log: RecordWriter) -> None:
        """Remember the work log; nothing is created until the first decision."""
        self._log = log

    def record(self, task: ResolvedTask, decision: Decision, mode: RouteMode) -> None:
        """Write the record of `decision`; raise `DecisionLogError` when it cannot be written."""
        data: dict[str, object] = {
            "decision": _kind(decision),
            "task_type": task.task_type,
            "mode": task.mode.value,
            "request": mode.value,
            "links": [_link(item) for item in _evaluations(decision)],
        }
        write_record(
            self._log, RecordKind.ACTION, RecordLevel.INFO, "router", "route.decision", data=data
        )


class FileInspectionLog:
    """Writes one record per account look."""

    def __init__(self, log: RecordWriter) -> None:
        """Remember the work log."""
        self._log = log

    def record(
        self, provider: str, look: str, outcome: str, destinations: tuple[str, ...] = ()
    ) -> None:
        """Write the record of one look; raise `DecisionLogError` when it cannot be written."""
        data: dict[str, object] = {
            "look": look,
            "outcome": outcome,
            "destinations": list(destinations),
        }
        write_record(
            self._log,
            RecordKind.ACTION,
            RecordLevel.INFO,
            "inspector",
            "inspection.look",
            provider=provider,
            data=data,
        )


class FileMcpLog:
    """Writes one record per MCP server event.

    The detail never holds arguments, task text or an account. A log that cannot be written must
    not take the server down: the first failure is shown through `warn`, later ones are counted,
    and when a write succeeds again a `mcp.log_gap` record says how many were lost.
    """

    def __init__(
        self,
        log: RecordWriter,
        warn: Callable[[str], None],
        *,
        on_failure: Callable[[], None] | None = None,
    ) -> None:
        """Remember the work log and where its own failures are shown.

        `on_failure` is called for every event that cannot be written: under the `fail_closed`
        policy the server passes its shutdown, so a server whose log is gone stops.
        """
        self._log = log
        self._warn = warn
        self._on_failure = on_failure
        self.failed = False
        self._lost = 0
        self._lock = threading.Lock()

    def record(self, event: str, detail: str) -> None:
        """Write one event record; a write failure is shown once and never raised."""
        with self._lock:
            try:
                if self._lost:
                    write_record(
                        self._log,
                        RecordKind.LOG_FAILURE,
                        RecordLevel.WARNING,
                        "mcp",
                        "mcp.log_gap",
                        data={"lost": self._lost},
                    )
                write_record(
                    self._log,
                    RecordKind.ACTION,
                    RecordLevel.INFO,
                    "mcp",
                    "mcp.event",
                    data={"event": event, "detail": detail},
                )
                self._lost = 0
            except DecisionLogError as error:
                self._lost += 1
                self.failed = True
                if self._lost == 1:
                    self._show(f"the MCP server log is not written: {error}")
                if self._on_failure is not None:
                    self._on_failure()

    def _show(self, text: str) -> None:
        """Show a warning; a standard error that is gone must not raise out of the log."""
        try:
            self._warn(text)
        except OSError:
            return


class FileQuarantineLog:
    """Writes the notes of the quarantine commands.

    A note that cannot be written is an error: a release the owner cannot find afterwards must be
    seen at once, not lost.
    """

    def __init__(self, log: RecordWriter) -> None:
        """Remember the work log."""
        self._log = log

    def record(self, line: str) -> None:
        """Write one note; the record format escapes control characters."""
        write_record(
            self._log,
            RecordKind.ACTION,
            RecordLevel.INFO,
            "quarantine",
            "quarantine.event",
            data={"line": line},
        )


class FileResidualLog:
    """Writes the processes a run could not rule out."""

    def __init__(self, log: RecordWriter) -> None:
        """Remember the work log."""
        self._log = log

    def unreadable(self, run_id: RunId, names: tuple[str, ...]) -> None:
        """Write one record per name; raise `DecisionLogError` when one cannot be written."""
        for name in names:
            self._observe("residual.unreadable", run_id, {"name": name})

    def held(self, run_id: RunId, names: tuple[str, ...]) -> None:
        """Write one record per spared process; a record that cannot be written raises."""
        for name in names:
            self._observe(
                "residual.held", run_id, {"name": name, "note": "started outside the run's life"}
            )

    def unseen(self, run_id: RunId) -> None:
        """Write the record that no sign of life was found; a failure raises."""
        self._observe("residual.unseen", run_id, {})

    def folder_kept(self, run_id: RunId, folder: str, reason: str) -> None:
        """Write that the run's folder could not be removed; a failure raises."""
        self._observe("residual.folder", run_id, {"folder": folder, "reason": reason})

    def _observe(self, action: str, run_id: RunId, data: dict[str, object]) -> None:
        """Write one observation of the reaper about a run."""
        write_record(
            self._log,
            RecordKind.OBSERVATION,
            RecordLevel.WARNING,
            "reaper",
            action,
            run_id=run_id.value,
            data=data,
        )


class FileCleanupObserver:
    """Writes what a cleanup looked at and signalled: the reaper's account of a run."""

    def __init__(self, log: RecordWriter) -> None:
        """Remember the work log."""
        self._log = log

    def looked(self, marker: str, round_number: int, sightings: Sequence[Sighting]) -> None:
        """Write one observation per process of the round; the first failure raises."""
        for item in sightings:
            self._write(
                RecordLevel.INFO,
                "reaper.observe",
                marker,
                {
                    "round": round_number,
                    "pid": item.pid,
                    "ppid": item.ppid,
                    "pgid": item.pgid,
                    "start_time": item.start_time,
                    "sources": list(item.sources),
                },
            )

    def signalled(self, marker: str, key: ProcessKey, signal: str, result: SignalResult) -> None:
        """Write one signal and what came of it; a refusal of the system is a warning."""
        level = RecordLevel.WARNING if result is SignalResult.DENIED else RecordLevel.INFO
        self._write(
            level,
            "reaper.signal",
            marker,
            {
                "pid": key.pid,
                "start_time": key.start_time,
                "signal": signal,
                "result": result.value,
            },
        )

    def refused(self, marker: str, refusal: Refusal) -> None:
        """Write that a logged process was left alone, and why."""
        self._write(
            RecordLevel.WARNING,
            "reaper.refused",
            marker,
            {"pid": refusal.pid, "start_time": refusal.start_time, "reason": refusal.reason},
        )

    def _write(self, level: RecordLevel, action: str, marker: str, data: dict[str, object]) -> None:
        """Write one observation of the reaper about the run `marker` names."""
        write_record(
            self._log, RecordKind.OBSERVATION, level, "reaper", action, run_id=marker, data=data
        )
