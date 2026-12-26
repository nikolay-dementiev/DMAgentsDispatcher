"""Closes runs whose supervisor died (PLAN-4 section 2, PLAN-5 slice 3).

A run is orphaned when it was claimed by a supervisor (state past ACCEPTED), is not TERMINAL and
its owner lock is no longer held. Its worker group is identified by the stored
process-group id together with the leader's start time, so a reused pid is never signalled.
Whatever else belongs to the run (by marker or by the folder it stayed in, never by what was
there before the run began) is ended by the cleanup rounds. The run then becomes `ORPHANED`
(ARCH L1432).
"""

import contextlib
import os
import signal
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from agents_dispatcher.adapters.system.json_report import report_text
from agents_dispatcher.adapters.system.protection import never_signalled
from agents_dispatcher.adapters.system.run_folders import run_folders
from agents_dispatcher.adapters.system.run_group import (
    SYSTEM_GROUP_MAX,
    group_is_ours,
    verified_group,
)
from agents_dispatcher.adapters.system.seatbelt_confinement import ProcessTable
from agents_dispatcher.adapters.system.sqlite_run_store import StoredRun
from agents_dispatcher.adapters.system.system_clock import MonotonicAwakeClock
from agents_dispatcher.application.cleanup_notes import held_notes
from agents_dispatcher.application.containment import CleanupResult, CleanupVerdict
from agents_dispatcher.application.errors import DecisionLogError, RunStoreError
from agents_dispatcher.application.logged_facts import with_logged
from agents_dispatcher.application.ports import (
    AcceptStamp,
    AwakeClock,
    BootIdentity,
    FinishRecord,
    OwnerWatch,
    ProcessLogReader,
    ResidualLog,
)
from agents_dispatcher.domain.attribution import RunFacts
from agents_dispatcher.domain.process import ProcessKey
from agents_dispatcher.domain.retention import KeptReason
from agents_dispatcher.domain.run import RunId, RunReport, RunState, Survivor, TerminalReason

POLL_S = 0.05


def fault_notes(run: StoredRun) -> tuple[str, ...]:
    """Return the note that names the supervisor's own account of its failure, if it gave one."""
    return (f"supervisor fault: {run.fault}",) if run.fault else ()


def orphan_report(
    run: StoredRun,
    duration_s: float,
    survivors: tuple[str, ...] = (),
    held: tuple[str, ...] = (),
    log_notes: tuple[str, ...] = (),
) -> RunReport:
    """Build the report of a run whose supervisor died: what is known, and that it is unfinished."""
    return RunReport(
        run_id=run.run_id,
        state=RunState.TERMINAL,
        terminal_reason=TerminalReason.ORPHANED,
        repo=run.repo,
        base_commit=run.base_commit,
        branch=None,
        commits_on_branch=0,
        worker_cli_version=run.cli_version,
        worker_model=None,
        worker_model_source=None,
        worker_exit_status=None,
        duration_s=duration_s,
        limits_configured=run.limits,
        limit_hit=None,
        survivors=survivors,
        result_text="",
        notes=(
            "the supervisor ended before the run did; the worker was stopped, nothing was sealed",
            *held_notes(held),
            *log_notes,
            *fault_notes(run),
        ),
        routing=run.routing,
    )


def unclaimed_report(run: StoredRun, duration_s: float) -> RunReport:
    """Build the report of a run that no supervisor ever claimed."""
    return RunReport(
        run_id=run.run_id,
        state=RunState.TERMINAL,
        terminal_reason=TerminalReason.LAUNCH_LOST,
        repo=run.repo,
        base_commit=None,
        branch=None,
        commits_on_branch=0,
        worker_cli_version=None,
        worker_model=None,
        worker_model_source=None,
        worker_exit_status=None,
        duration_s=duration_s,
        limits_configured=run.limits,
        limit_hit=None,
        survivors=(),
        result_text="",
        notes=("the starter ended before a supervisor claimed the run", *fault_notes(run)),
        routing=run.routing,
    )


class UnfinishedRuns(Protocol):
    """The store operations the sweep uses."""

    def unfinished(self) -> list[StoredRun]:
        """Return the runs that are not TERMINAL."""
        ...

    def finish(self, run_id: RunId, record: FinishRecord) -> None:
        """Store the terminal outcome."""
        ...

    def finish_unclaimed(self, run_id: RunId, record: FinishRecord) -> bool:
        """Close a run nobody took over; False when it is no longer ACCEPTED."""
        ...

    def acceptance(self, run_id: RunId) -> AcceptStamp | None:
        """Return the awake stamp of the accept, if the row has one."""
        ...

    def quarantine(
        self,
        run_id: RunId,
        record: FinishRecord,
        survivors: Sequence[Survivor],
        *,
        path_until: float | None = None,
    ) -> None:
        """Hold a run whose processes could not be shown gone, with the sweep's folder bound."""
        ...


class OrphanSweeper:
    """Stops what an earlier, dead supervisor left behind and closes its runs."""

    def __init__(  # noqa: PLR0913 - the composition root wires exactly these collaborators
        self,
        store: UnfinishedRuns,
        table: ProcessTable,
        owners: OwnerWatch,
        *,
        term_grace_s: float,
        kill_wait_s: float,
        unclaimed_after_s: float,
        run_area: str,
        containment: Callable[[RunFacts], CleanupResult],
        protected: Callable[[str], frozenset[ProcessKey]],
        epoch_s: Callable[[], float] = time.time,
        awake: AwakeClock | None = None,
        notify: Callable[[str], None],
        residuals: ResidualLog,
        fail_closed: bool = True,
        logged: ProcessLogReader | None = None,
        boot: BootIdentity | None = None,
    ) -> None:
        """Keep the store, the process table, the owner probe, the timings and the clock.

        `unclaimed_after_s` is how old an ACCEPTED run must be before it counts as abandoned.
        `notify` receives the message about a run `sweep` could not close. `containment` runs the
        cleanup rounds for the run's facts; `protected` names the other live runs' processes.
        Under `fail_closed` (the default policy) a log line that cannot be written is raised once
        the run is closed and what it left is stopped; otherwise it is told through `notify`.
        """
        self._store = store
        self._table = table
        self._owners = owners
        self._term_grace_s = term_grace_s
        self._kill_wait_s = kill_wait_s
        self._unclaimed_after_s = unclaimed_after_s
        self._epoch_s = epoch_s
        self._awake = awake or MonotonicAwakeClock()
        self._notify = notify
        self._run_area = run_area
        self._containment = containment
        self._protected = protected
        self._residuals = residuals
        self._fail_closed = fail_closed
        self._logged = logged
        self._boot = boot
        self._log_failures: list[str] = []

    def sweep(self) -> list[RunId]:
        """Stop and close every unfinished run that has no live owner.

        An unclaimed run counts only after its startup time has passed. A run that cannot be
        closed is reported through `notify` and left for the next sweep, so one broken row never
        blocks the caller; `close_if_orphaned` of that very run still raises.
        """
        closed: list[RunId] = []
        for run in self._store.unfinished():
            try:
                if self._close(run):
                    closed.append(run.run_id)
            except (RunStoreError, OSError) as error:
                self._notify(
                    f"run {run.run_id.value} could not be closed ({error}); "
                    "it is left for the next sweep"
                )
        self._raise_log_failures()
        return closed

    def close_if_orphaned(self, run_id: RunId) -> bool:
        """Close the named run when it is orphaned; False when it is not, or was closed already."""
        closed = any(self._close(run) for run in self._store.unfinished() if run.run_id == run_id)
        self._raise_log_failures()
        return closed

    def _raise_log_failures(self) -> None:
        """Raise what the SDK log could not take during this sweep, after every run was handled."""
        failures, self._log_failures = self._log_failures, []
        if failures:
            raise DecisionLogError("; ".join(failures))

    def _log_failed(self, run: StoredRun, error: DecisionLogError) -> str:
        """Apply the policy to a line that could not be written; return the text of the failure."""
        text = f"run {run.run_id.value}: the SDK log could not be written: {error}"
        if self._fail_closed:
            self._log_failures.append(text)
        else:
            self._notify(text)
        return f"the SDK log could not be written: {error}"

    def _close(self, run: StoredRun) -> bool:
        """Stop what the run left behind and close it; False when it is not an orphan.

        A QUARANTINED run is never an orphan: its supervisor ended on purpose, and only an
        explicit resolution ends it. A run whose processes cannot be shown gone is quarantined
        with the outcome it would have ended as.
        """
        if run.state is RunState.QUARANTINED:
            return False
        if run.state is RunState.ACCEPTED:
            return self._close_unclaimed(run)
        if self._owners.owner_alive(run.run_id):
            return False
        swept_at = self._epoch_s()
        bound = self._bound(run, swept_at)
        self._stop_group(run)
        facts, read_notes = with_logged(
            self._facts(run, bound), run.run_id, self._logged, self._boot
        )
        result = self._containment(facts)
        held = tuple(f"pid {key.pid}" for key in result.residual)
        notes = (
            *read_notes,
            *self._log_held(run, held),
            *(self._log_failed(run, DecisionLogError(fault)) for fault in result.log_faults),
            *self._kept_folder(run),
        )
        survivors = tuple(
            f"pid {pid}"
            for pid in sorted(
                {key.pid for key in result.killed} | {item.key.pid for item in result.survivors}
            )
        )
        duration = max(0.0, self._epoch_s() - run.started_at)
        record = FinishRecord(
            terminal_reason=TerminalReason.ORPHANED,
            branch=None,
            commits_on_branch=0,
            limit_hit=None,
            worker_exit_status=None,
            duration_s=duration,
            report_json=report_text(orphan_report(run, duration, survivors, held, notes)),
            kept_reason=KeptReason.ORPHANED,
        )
        try:
            if (
                result.survivors
                or result.residual
                or (result.verdict is CleanupVerdict.CLEANUP_UNCERTAIN)
            ):
                self._store.quarantine(run.run_id, record, result.unresolved(), path_until=bound)
            else:
                self._store.finish(run.run_id, record)
        except RunStoreError:
            # Another process closed the run first; that is not a failure, but anything else is.
            if any(other.run_id == run.run_id for other in self._store.unfinished()):
                raise
            return False
        return True

    def _close_unclaimed(self, run: StoredRun) -> bool:
        """End an ACCEPTED run whose starter is gone; a supervisor that claims it first wins."""
        age = self._epoch_s() - run.started_at
        if not self._abandoned(run, age) or self._owners.owner_alive(run.run_id):
            return False  # a live `start` may still be waiting for its acknowledgement
        report = unclaimed_report(run, age)
        record = FinishRecord(
            terminal_reason=TerminalReason.LAUNCH_LOST,
            branch=None,
            commits_on_branch=0,
            limit_hit=None,
            worker_exit_status=None,
            duration_s=age,
            report_json=report_text(report),
        )
        return self._store.finish_unclaimed(run.run_id, record)

    def _abandoned(self, run: StoredRun, age: float) -> bool:
        """Say whether an ACCEPTED run has waited too long for its supervisor.

        Starter and supervisor sleep with the machine, so within one boot the awake time counts;
        after another boot neither of them is there. Without a boot id to compare, or a stamp,
        the calendar `age` decides.
        """
        stamp = self._store.acceptance(run.run_id)
        boot = None if self._boot is None else self._boot.boot_id()
        if stamp is None or stamp.boot_id is None or boot is None:
            return age > self._unclaimed_after_s
        if stamp.boot_id != boot:
            return True
        return self._awake.awake_s() - stamp.awake_s > self._unclaimed_after_s

    def _stop_group(self, run: StoredRun) -> None:
        """TERM, wait, KILL the stored group, but only when it is still the same group."""
        if run.pgid is None or run.pg_start_time is None:
            return
        if not group_is_ours(self._table, run.pgid, run.pg_start_time):
            return
        if run.pgid <= SYSTEM_GROUP_MAX or run.pgid == os.getpgrp():
            return  # a damaged row must never make us signal everything, launchd or ourselves
        self._signal_group(run.pgid, signal.SIGTERM)
        self._wait_until_empty(run.pgid, self._term_grace_s)
        if self._table.group_members(run.pgid):
            self._signal_group(run.pgid, signal.SIGKILL)
            self._wait_until_empty(run.pgid, self._kill_wait_s)

    def _bound(self, run: StoredRun, swept_at: float) -> float:
        """Return the latest start time at which a process can be the run's by its folder alone.

        Owner decision 2026-11-21: the folder rule stops at the run's last sign of life, so a shell
        a person opened in the folder after the crash is never taken for the run's. A live stored
        group means the run is alive now: the bound is the start of the sweep. A run with no sign
        of life is bounded by its own start, so the folder attributes nothing for it.
        """
        if verified_group(self._table, run.pgid, run.pg_start_time) != -1:
            return swept_at
        alive = self._owners.last_alive(run.run_id)
        if alive is None:
            self._log_unseen(run)
            return run.started_at
        return min(swept_at, max(alive, run.started_at))

    def _log_unseen(self, run: StoredRun) -> None:
        """Say in the SDK log that no sign of life was found; a failing log is told, not hidden."""
        try:
            self._residuals.unseen(run.run_id)
        except DecisionLogError as error:
            self._log_failed(run, error)

    def _log_held(self, run: StoredRun, held: tuple[str, ...]) -> tuple[str, ...]:
        """Write the spared processes to the SDK log; return a note when that could not be done."""
        if not held:
            return ()
        try:
            self._residuals.held(run.run_id, held)
        except DecisionLogError as error:
            return (self._log_failed(run, error),)
        return ()

    def _kept_folder(self, run: StoredRun) -> tuple[str, ...]:
        """Name the run's sandbox when it is still there: nothing was sealed from it."""
        sandbox = Path(self._run_area) / run.run_id.sandbox_name
        return (f"the run folder is kept: {sandbox}",) if sandbox.is_dir() else ()

    def _facts(self, run: StoredRun, bound: float) -> RunFacts:
        """Collect what is known about a dead run: no ledger survives, so only what is stored."""
        marker = run.run_id.value
        sandbox = Path(self._run_area) / run.run_id.sandbox_name
        group = verified_group(self._table, run.pgid, run.pg_start_time)
        return RunFacts(
            marker=marker,
            # The shim starts after the run was accepted, so nothing older than that is the run's,
            # whatever the stored leader start time says.
            shim=ProcessKey(group, max(run.pg_start_time or 0.0, run.started_at)),
            group=group,
            roots=run_folders(sandbox),
            remembered=frozenset(),
            protected_pids=never_signalled(self._table),
            protected_keys=self._protected(marker),
            path_until=bound,
        )

    @staticmethod
    def _signal_group(pgid: int, number: int) -> None:
        """Signal a process group; a group that is gone, or holds only zombies, is fine.

        macOS answers EPERM when every member is a zombie that its parent has not reaped yet.
        """
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, number)

    def _wait_until_empty(self, pgid: int, seconds: float) -> None:
        """Wait for the group to empty, at most `seconds`."""
        deadline = time.monotonic() + seconds
        while self._table.group_members(pgid) and time.monotonic() < deadline:
            time.sleep(POLL_S)
