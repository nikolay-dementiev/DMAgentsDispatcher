"""Resolves a quarantined run: look again, settle it, or let the owner release it.

A run is quarantined when a process of it could not be ended or shown gone. Nothing ends it by
itself: a fresh look that finds the run empty settles it with the outcome it would have had; a
live process leaves it held. The owner can release it instead, which frees the provider slot but
proves nothing about the processes, so the sandbox stays until a later look shows them gone.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum
from typing import Protocol

from agents_dispatcher.application.call_warnings import LOG_LINE_LOST
from agents_dispatcher.application.cleanup_notes import unreadable_notes
from agents_dispatcher.application.errors import (
    DecisionLogError,
    QuarantineStateError,
    ReleaseNotConfirmedError,
    UnknownRunError,
    WorkspaceError,
)
from agents_dispatcher.application.ports import (
    AbsenceLook,
    FinishRecord,
    HeldRun,
    KeptWorkspace,
    QuarantineEvents,
    QuarantineLedger,
    ReportAmender,
    RunSweeper,
    SealedResult,
)
from agents_dispatcher.application.reply import Notice
from agents_dispatcher.domain.routing import TaskMode
from agents_dispatcher.domain.run import RunId, RunState, Survivor, TerminalReason

RELEASE_NOTE = "released by operator"


class ResolutionOutcome(Enum):
    """What a resolution did."""

    SETTLED = "SETTLED"
    STILL_QUARANTINED = "STILL_QUARANTINED"
    RELEASED = "RELEASED"
    VERIFIED = "VERIFIED"
    STILL_UNVERIFIED = "STILL_UNVERIFIED"


# The outcomes that leave the run held: the call is pending, not done.
STILL_HELD = frozenset({ResolutionOutcome.STILL_QUARANTINED, ResolutionOutcome.STILL_UNVERIFIED})


@dataclass(frozen=True)
class Resolution:
    """The result of one resolution; `warnings` are things that went wrong after it took effect."""

    run_id: RunId
    outcome: ResolutionOutcome
    survivors: tuple[Survivor, ...] = ()
    warnings: tuple[Notice, ...] = ()


# What went wrong in a resolution beside a lost line of the quarantine log.
QUARANTINE_FOLLOW_UP = "QUARANTINE_FOLLOW_UP"


class ResolveQuarantine:
    """The quarantine commands and the re-check that `start` runs."""

    def __init__(  # noqa: PLR0913 - the composition root wires exactly these collaborators
        self,
        *,
        ledger: QuarantineLedger,
        look: AbsenceLook,
        workspace: KeptWorkspace,
        amender: ReportAmender,
        events: QuarantineEvents,
        epoch_s: Callable[[], float],
        stamp: Callable[[float], str],
        warn: Callable[[str], None],
        follow_up: Callable[[str], None],
    ) -> None:
        """Keep the collaborators; `stamp` writes an epoch time as the text a note carries.

        `warn` takes the lines the log lost, `follow_up` what else went wrong in a re-check.
        """
        self._ledger = ledger
        self._look = look
        self._workspace = workspace
        self._amender = amender
        self._events = events
        self._epoch_s = epoch_s
        self._stamp = stamp
        self._warn = warn
        self._follow_up = follow_up

    def resolve(self, run_id: RunId) -> Resolution:
        """Look again at a quarantined run, or at a released run whose absence is unverified."""
        run = self._require(run_id)
        if run.state is RunState.QUARANTINED:
            return self._settle(run)
        if run.state is RunState.TERMINAL and _awaits_verification(run):
            return self._verify(run)
        message = f"run {run_id.value} is {run.state.name}: there is nothing to resolve"
        raise QuarantineStateError(message)

    def release(self, run_id: RunId, *, confirm: str) -> Resolution:
        """End a quarantined run on the owner's word; it neither proves absence nor completion."""
        if confirm != run_id.value:
            message = f"the confirmation must repeat the run id {run_id.value} exactly"
            raise ReleaseNotConfirmedError(message)
        run = self._require(run_id)
        if run.state is not RunState.QUARANTINED:
            message = f"run {run_id.value} is {run.state.name}: only a quarantined run is released"
            raise QuarantineStateError(message)
        kept = self._kept(run_id)
        now = self._epoch_s()
        record = replace(
            kept,
            terminal_reason=TerminalReason.FAILED,
            report_json=self._amender.amend(
                kept.report_json,
                branch=None,
                commits=0,
                notes=(RELEASE_NOTE,),
                resolved=False,
                reason=TerminalReason.FAILED,
            ),
        )
        self._ledger.release(run_id, record, note=RELEASE_NOTE, released_at=now)
        warnings = self._log(f"{self._stamp(now)} QUARANTINE_RELEASED run={run_id.value}")
        return Resolution(run_id, ResolutionOutcome.RELEASED, warnings=warnings)

    def recheck_all(self) -> list[Resolution]:
        """Look at every run that waits for a look; a look that fails is logged and skipped."""
        results: list[Resolution] = []
        for run_id in self._ledger.awaiting():
            try:
                resolution = self.resolve(run_id)
                self._tell(run_id, resolution.warnings)
                results.append(resolution)
            except Exception as error:  # noqa: BLE001 - a start must never fail on a look; logged
                for warning in self._log(
                    f"{self._stamp(self._epoch_s())} QUARANTINE_RECHECK_FAILED "
                    f"run={run_id.value} error={error}"
                ):
                    self._warn(warning.message)
        return results

    def _tell(self, run_id: RunId, warnings: tuple[Notice, ...]) -> None:
        """Tell what followed a look nobody asked for, so each says which run it is about."""
        for warning in warnings:
            text = warning.message
            if warning.code == LOG_LINE_LOST:
                self._warn(text)
                continue
            self._follow_up(text if run_id.value in text else f"run {run_id.value}: {text}")

    def _log_unreadable(self, run: HeldRun, names: tuple[str, ...]) -> None:
        """Write the unreadable processes of a look to the log; a lost line is only a warning."""
        for name in names:
            for warning in self._log(
                f"{self._stamp(self._epoch_s())} UNREADABLE_RESIDUAL run={run.run_id.value} {name}"
            ):
                self._warn(warning.message)

    def _log(self, line: str) -> tuple[Notice, ...]:
        """Write one log line; a log that cannot be written is a warning, never a failure."""
        try:
            self._events.record(line)
        except DecisionLogError as error:
            return (Notice(LOG_LINE_LOST, f"the quarantine log could not be written: {error}"),)
        return ()

    def _require(self, run_id: RunId) -> HeldRun:
        """Return the run, or raise `UnknownRunError`."""
        run = self._ledger.held(run_id)
        if run is None:
            message = f"no run with id {run_id.value}"
            raise UnknownRunError(message)
        return run

    def _kept(self, run_id: RunId) -> FinishRecord:
        """Return the outcome the run would have ended as; a quarantined run always has one."""
        kept = self._ledger.pending(run_id)
        if kept is None:
            message = f"run {run_id.value} is quarantined but no outcome was kept for it"
            raise QuarantineStateError(message)
        return kept

    def _settle(self, run: HeldRun) -> Resolution:
        """End the run with the outcome it would have had when a fresh look finds it empty."""
        found = self._look.look(run.run_id)
        if not found.empty:
            return Resolution(
                run.run_id,
                ResolutionOutcome.STILL_QUARANTINED,
                found.survivors,
                warnings=_follow_ups(found.notes),
            )
        if found.residual:
            return Resolution(
                run.run_id,
                ResolutionOutcome.STILL_QUARANTINED,
                warnings=_follow_ups((*found.notes, _held_folder(run, found.residual))),
            )
        kept = self._kept(run.run_id)
        self._log_unreadable(run, found.unreadable)
        sealed = (
            self._workspace.seal(run)
            if run.mode is TaskMode.WRITE
            else SealedResult(branch=None, commits_on_branch=0)
        )
        now = self._epoch_s()
        note = (
            f"quarantined, absence verified at {self._stamp(now)}, "
            "files may have changed after the worker's exit"
        )
        record = replace(
            kept,
            branch=sealed.branch,
            commits_on_branch=sealed.commits_on_branch,
            report_json=self._amender.amend(
                kept.report_json,
                branch=sealed.branch,
                commits=sealed.commits_on_branch,
                notes=(note, *unreadable_notes(found.unreadable)),
                resolved=True,
                reason=kept.terminal_reason,
            ),
        )
        self._ledger.settle(run.run_id, record, verified_at=now)
        warnings = (
            *_follow_ups(found.notes),
            *self._log(f"{self._stamp(now)} QUARANTINE_SETTLED run={run.run_id.value}"),
            *self._remove(run),
        )
        return Resolution(run.run_id, ResolutionOutcome.SETTLED, warnings=warnings)

    def _verify(self, run: HeldRun) -> Resolution:
        """Remove the sandbox of a released run once a fresh look finds it empty."""
        found = self._look.look(run.run_id)
        if not found.empty:
            return Resolution(
                run.run_id,
                ResolutionOutcome.STILL_UNVERIFIED,
                found.survivors,
                warnings=_follow_ups(found.notes),
            )
        if found.residual:
            return Resolution(
                run.run_id,
                ResolutionOutcome.STILL_UNVERIFIED,
                warnings=_follow_ups((*found.notes, _held_folder(run, found.residual))),
            )
        self._log_unreadable(run, found.unreadable)
        removal = self._remove(run)
        if removal:
            return Resolution(
                run.run_id,
                ResolutionOutcome.STILL_UNVERIFIED,
                warnings=(*_follow_ups(found.notes), *removal),
            )
        now = self._epoch_s()
        self._ledger.mark_verified(run.run_id, verified_at=now)
        warnings = (
            *_follow_ups(found.notes),
            *self._log(f"{self._stamp(now)} QUARANTINE_VERIFIED run={run.run_id.value}"),
        )
        return Resolution(run.run_id, ResolutionOutcome.VERIFIED, warnings=warnings)

    def _remove(self, run: HeldRun) -> tuple[Notice, ...]:
        """Remove the sandbox; the run is already over, so a failure is only reported."""
        try:
            self._workspace.remove(run)
        except (OSError, WorkspaceError) as error:
            message = f"the sandbox of run {run.run_id.value} could not be removed: {error}"
            return (Notice(QUARANTINE_FOLLOW_UP, message),)
        return ()


class Rechecker(Protocol):
    """Looks at every run that waits for a look."""

    def recheck_all(self) -> list[Resolution]:
        """Look at each waiting run; never raise."""
        ...


class SweepAndRecheck:
    """The sweep `start` runs, followed by another look at every held run.

    A run the sweep has just sent to quarantine is looked at at once; the look is bounded by the
    cleanup rounds, so the extra time per held run has a ceiling.
    """

    def __init__(self, sweeper: RunSweeper, rechecker: Rechecker) -> None:
        """Keep the sweep and the re-check."""
        self._sweeper = sweeper
        self._rechecker = rechecker

    def sweep(self) -> list[RunId]:
        """Sweep abandoned runs, then re-check held ones; return what the sweep closed."""
        closed = self._sweeper.sweep()
        self._rechecker.recheck_all()
        return closed


def _follow_ups(texts: tuple[str, ...]) -> tuple[Notice, ...]:
    """Code what the look and the workspace tell."""
    return tuple(Notice(QUARANTINE_FOLLOW_UP, text) for text in texts)


def _held_folder(run: HeldRun, holders: tuple[str, ...]) -> str:
    """Say why the sandbox stays: processes outside the run stand in it and are not touched."""
    return (
        f"the sandbox of run {run.run_id.value} is kept: {', '.join(holders)} hold a path in it; "
        "leave the folder and look again, or release the run"
    )


def _awaits_verification(run: HeldRun) -> bool:
    """Return whether a terminal run was released and its absence is still unverified."""
    return run.released_at is not None and run.absence_verified_at is None
