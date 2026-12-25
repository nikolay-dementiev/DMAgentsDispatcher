"""Tests of the RunTask use case with spies for every port."""

import unittest
from dataclasses import dataclass, replace

from agents_dispatcher.adapters.system.json_report import JsonReportRenderer
from agents_dispatcher.application.errors import (
    DecisionLogError,
    LaunchError,
    RunStoreError,
    WorkLogError,
)
from agents_dispatcher.application.ports import (
    EgressEndpoint,
    ExecutionOutcome,
    ProcessIdentity,
    SealedResult,
    ToolCall,
    WorkerInvocation,
    WorkerOutcome,
)
from agents_dispatcher.application.run_task import RunTask
from agents_dispatcher.domain.routing import TaskMode
from agents_dispatcher.domain.run import (
    LimitKind,
    Limits,
    RunReport,
    RunState,
    Survivor,
    TaskSpec,
    TerminalReason,
)
from tests.support.clock import FakeClock
from tests.support.routing import ROUTING
from tests.support.run_spies import (
    BASE,
    RUN_ID,
    Journal,
    SpyConfinement,
    SpyEgress,
    SpyLogGuard,
    SpyOwners,
    SpyResidualLog,
    SpyStops,
    SpyStore,
    SpyToolLog,
    SpyToolStream,
    SpyWatch,
    SpyWorker,
    SpyWorkspace,
)

LEFTOVER = Survivor(pid=9, start_time=1000.0, sources=("group",))
DEFAULT_LIMITS = Limits(hard_s=3600.0, memory_bytes=2_147_483_648)
SPEC = TaskSpec(repo="/work/example", task="fix the bug")
SUPERVISOR = ProcessIdentity(pgid=777, start_time_s=5.5)


@dataclass
class Rig:
    """A use case wired to spies, plus the spies."""

    task: RunTask
    journal: Journal
    workspace: SpyWorkspace
    egress: SpyEgress
    worker: SpyWorker
    confinement: SpyConfinement
    store: SpyStore
    stops: SpyStops
    watch: SpyWatch
    residuals: SpyResidualLog
    guard: SpyLogGuard
    tool_log: SpyToolLog


def make_rig() -> Rig:
    """Build a use case where every port is a spy sharing one journal."""
    journal = Journal()
    clock = FakeClock(start=100.0)
    workspace = SpyWorkspace(journal)
    egress = SpyEgress(journal)
    worker = SpyWorker(journal)
    confinement = SpyConfinement(journal, clock)
    store = SpyStore(journal)
    stops = SpyStops(journal)
    watch = SpyWatch(journal)
    residuals = SpyResidualLog(journal)
    guard = SpyLogGuard(journal)
    tool_log = SpyToolLog()
    task = RunTask(
        workspace=workspace,
        egress=egress,
        worker=worker,
        confinement=confinement,
        store=store,
        clock=clock,
        owners=SpyOwners(journal),
        stops=stops,
        renderer=JsonReportRenderer(),
        default_limits=DEFAULT_LIMITS,
        watch=watch,
        residuals=residuals,
        log_guard=guard,
        tool_log=tool_log,
    )
    return Rig(
        task,
        journal,
        workspace,
        egress,
        worker,
        confinement,
        store,
        stops,
        watch,
        residuals,
        guard,
        tool_log,
    )


class HappyPathTests(unittest.TestCase):
    """One run that completes."""

    def test_ports_are_called_in_the_designed_order(self) -> None:
        """Workspace first, proxy before the worker, cleanup last."""
        rig = make_rig()
        rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(
            rig.journal.events,
            [
                "owner.hold",
                "store.claim",
                "workspace.prepare",
                "worker.version",
                "store.workspace",
                "stops.ask",
                "watch.before",
                "egress.start",
                "worker.command",
                "store.state RUNNING",
                "confinement.run",
                "store.process",
                "egress.stop",
                "watch.after",
                "worker.parse",
                "store.state FINALIZING",
                "workspace.seal",
                "store.finish COMPLETED",
                "workspace.retire",
                "owner.discard",
                "owner.release",
            ],
            msg="call order",
        )

    def test_the_report_describes_the_completed_run(self) -> None:
        """Fields come from the ports, the duration from the injected clock."""
        report = make_rig().task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertIsInstance(report, RunReport, msg="a report is returned")
        self.assertEqual(report.terminal_reason, TerminalReason.COMPLETED, msg="reason")
        self.assertEqual(report.state, RunState.TERMINAL, msg="state")
        self.assertEqual(report.run_id, RUN_ID, msg="run id")
        self.assertEqual(report.base_commit, BASE, msg="base commit")
        self.assertEqual(report.branch, RUN_ID.branch_name, msg="branch")
        self.assertEqual(report.commits_on_branch, 1, msg="commits")
        self.assertEqual(report.worker_cli_version, "2.1.304", msg="cli version")
        self.assertEqual(report.worker_model, "claude-sonnet-5-5", msg="the model the CLI reported")
        self.assertEqual(report.worker_model_source, "reported", msg="the CLI named it")
        self.assertEqual(report.worker_exit_status, 0, msg="exit status")
        self.assertEqual(report.duration_s, 7.0, msg="duration from the injected clock")
        self.assertEqual(report.result_text, "done", msg="result text")
        self.assertEqual(report.notes, ("uncommitted changes not included",), msg="notes")
        self.assertEqual(report.survivors, (), msg="no survivors")
        self.assertIsNone(report.limit_hit, msg="no limit hit")

    def test_the_confinement_is_told_where_the_proxy_listens(self) -> None:
        """The profile opens exactly the proxy port, so the endpoint must reach the confinement."""
        rig = make_rig()
        rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(
            rig.confinement.egress_seen,
            [EgressEndpoint(host="127.0.0.1", port=40123)],
            msg="the endpoint the proxy returned",
        )

    def test_a_worker_that_names_no_model_is_reported_with_the_requested_one(self) -> None:
        """Codex prints no model: the report shows the requested model and says so."""
        rig = make_rig()
        rig.worker.outcome = WorkerOutcome(succeeded=True, result_text="done", model=None)
        routing = replace(ROUTING, model="m-stored", effort="high")
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, routing)
        self.assertEqual(report.worker_model, "m-stored", msg="the requested model")
        self.assertEqual(report.worker_model_source, "requested", msg="labelled as requested")

    def test_a_run_that_never_reached_the_worker_names_no_model(self) -> None:
        """No verdict, no model claim, in either field."""
        rig = make_rig()
        rig.stops.requested_now = True
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertIsNone(report.worker_model, msg="no model")
        self.assertIsNone(report.worker_model_source, msg="no source")

    def test_the_worker_is_invoked_with_the_model_and_effort_of_the_stored_routing(self) -> None:
        """The decision made at accept is obeyed: nothing is resolved again at run time."""
        rig = make_rig()
        routing = replace(ROUTING, model="m-stored", effort="high")
        rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, routing)
        self.assertEqual(
            rig.worker.invocations,
            [WorkerInvocation(model="m-stored", effort="high", mode=TaskMode.WRITE)],
            msg="the stored model and effort reach the worker",
        )

    def test_every_report_carries_the_routing_the_run_was_accepted_with(self) -> None:
        """Completed, stopped before the worker and failed before the worktree alike."""
        rig = make_rig()
        self.assertEqual(
            rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING).routing, ROUTING, msg="done"
        )
        stopped = make_rig()
        stopped.stops.requested_now = True
        self.assertEqual(
            stopped.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING).routing,
            ROUTING,
            msg="stopped early",
        )

    def test_a_read_task_is_confined_as_read_and_never_sealed(self) -> None:
        """No branch, no commits, and the worker and the confinement both know the mode."""
        rig = make_rig()
        report = rig.task.supervise(
            SPEC, RUN_ID, SUPERVISOR, replace(ROUTING, task_type="audit", mode=TaskMode.READ)
        )
        self.assertNotIn("workspace.seal", rig.journal.events, msg="nothing to seal")
        self.assertEqual((report.branch, report.commits_on_branch), (None, 0), msg="no branch")
        self.assertIn("read task: no result branch", report.notes, msg="the note says so")
        self.assertNotIn("worker made no changes", report.notes, msg="not the write note")
        self.assertEqual(rig.confinement.modes, [TaskMode.READ], msg="confined as read")
        self.assertEqual(rig.worker.invocations[0].mode, TaskMode.READ, msg="invoked as read")

    def test_a_write_task_is_confined_as_write_and_sealed(self) -> None:
        """The write path is unchanged."""
        rig = make_rig()
        rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertIn("workspace.seal", rig.journal.events, msg="sealed")
        self.assertEqual(rig.confinement.modes, [TaskMode.WRITE], msg="confined as write")

    def test_a_routing_without_a_model_never_starts_a_worker(self) -> None:
        """Only a row from before routing lacks a model; it is not guessed at."""
        rig = make_rig()
        report = rig.task.supervise(
            SPEC, RUN_ID, SUPERVISOR, replace(ROUTING, model=None, effort=None)
        )
        self.assertEqual(rig.worker.invocations, [], msg="no worker command was built")
        self.assertEqual(
            report.terminal_reason, TerminalReason.LAUNCH_LOST, msg="a worker that never started"
        )
        self.assertTrue(any("no model" in note for note in report.notes), msg="a note says why")

    def test_the_worker_gets_the_configured_limits_and_the_overrides(self) -> None:
        """Defaults apply unless the task overrides them."""
        rig = make_rig()
        rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        rig.task.supervise(
            TaskSpec(repo="/work/example", task="x", hard_s=5.0, memory_bytes=99),
            RUN_ID,
            SUPERVISOR,
            ROUTING,
        )
        self.assertEqual(
            rig.confinement.limits_seen,
            [DEFAULT_LIMITS, Limits(hard_s=5.0, memory_bytes=99)],
            msg="limits per run",
        )

    def test_the_store_sees_the_process_identity_and_the_finish_record(self) -> None:
        """The group identity is stored while the worker runs, the result at the end."""
        rig = make_rig()
        rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(rig.store.identities[0].pgid, 4242, msg="identity stored")
        self.assertEqual(rig.store.workspace_facts[0][0], BASE, msg="record has base commit")
        self.assertEqual(rig.store.workspace_facts[0][1], "2.1.304", msg="record has version")
        self.assertEqual(rig.store.finished[0].commits_on_branch, 1, msg="finish has commits")
        self.assertIsNone(rig.store.finished[0].limit_hit, msg="finish has no limit")

    def test_a_run_without_changes_has_no_branch(self) -> None:
        """Q4: nothing sealed means no branch in the report."""
        rig = make_rig()
        rig.workspace.sealed = SealedResult(branch=None, commits_on_branch=0)
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertIsNone(report.branch, msg="no branch")
        self.assertEqual(report.commits_on_branch, 0, msg="no commits")
        self.assertIn("worker made no changes", report.notes, msg="note explains it")

    def test_proxy_faults_reach_the_report_notes(self) -> None:
        """A listener that failed during the run is named in the report, not only in a log."""
        rig = make_rig()
        rig.egress.canned_faults = ("accept failed: too many open files",)
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertIn(
            "proxy: accept failed: too many open files", report.notes, msg="the fault is a note"
        )

    def test_a_clean_proxy_adds_no_note(self) -> None:
        """No fault, no note."""
        report = make_rig().task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(report.notes, ("uncommitted changes not included",), msg="notes unchanged")

    def test_the_sandbox_is_removed_when_nothing_survived(self) -> None:
        """Retirement keeps nothing on the happy path."""
        rig = make_rig()
        rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(rig.workspace.keep_sandbox_calls, [False], msg="sandbox removed")
        self.assertIn("owner.discard", rig.journal.events, msg="and its lock file")


class FailurePathTests(unittest.TestCase):
    """Runs that do not complete: each gets its own terminal reason."""

    def test_a_failed_worker_gives_failed(self) -> None:
        """The worker adapter says the run did not succeed."""
        rig = make_rig()
        rig.worker.outcome = WorkerOutcome(succeeded=False, result_text="boom")
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(report.terminal_reason, TerminalReason.FAILED, msg="reason")
        self.assertEqual(report.result_text, "boom", msg="text is kept")
        self.assertEqual(rig.store.finished[0].terminal_reason, TerminalReason.FAILED, msg="stored")

    def test_a_limit_hit_gives_resource_limit(self) -> None:
        """A watchdog kill for time or memory is RESOURCE_LIMIT and names the limit."""
        rig = make_rig()
        rig.confinement.outcome = ExecutionOutcome(
            exit_status=None, stdout="", limit_hit=LimitKind.TIME
        )
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(report.terminal_reason, TerminalReason.RESOURCE_LIMIT, msg="reason")
        self.assertEqual(report.limit_hit, LimitKind.TIME, msg="limit named")

    def test_a_lost_observation_gives_failed_with_the_loss_in_a_note(self) -> None:
        """A run that could not be measured is FAILED, not RESOURCE_LIMIT: nothing was breached."""
        rig = make_rig()
        rig.confinement.outcome = ExecutionOutcome(
            exit_status=None, stdout="", observation_lost="disk walk is 7.0 s old"
        )
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(report.terminal_reason, TerminalReason.FAILED, msg="reason")
        self.assertIsNone(report.limit_hit, msg="no limit was measured")
        self.assertIn(
            "RESOURCE_OBSERVATION_LOST: disk walk is 7.0 s old", report.notes, msg="loss note"
        )
        self.assertEqual(report.problem, "RESOURCE_OBSERVATION_LOST", msg="and as a code")

    def test_a_lost_view_with_a_leftover_process_holds_the_run_and_seals_nothing(self) -> None:
        """A lost launcher whose worker cannot be ended: quarantine, and the sandbox stays."""
        rig = make_rig()
        rig.confinement.outcome = ExecutionOutcome(
            exit_status=None,
            stdout="",
            observation_lost="the launcher is gone",
            survivors=("pid 9",),
            unresolved=(LEFTOVER,),
        )
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(report.state, RunState.QUARANTINED, msg="the run is held back")
        self.assertIn(
            "RESOURCE_OBSERVATION_LOST: the launcher is gone", report.notes, msg="the loss is named"
        )
        self.assertNotIn("workspace.seal", rig.journal.events, msg="nothing is sealed")
        self.assertEqual(rig.workspace.keep_sandbox_calls, [True], msg="sandbox kept")
        self.assertNotIn("owner.discard", rig.journal.events, msg="a kept run keeps its lock")

    def test_unreadable_processes_are_named_in_a_note_and_the_run_is_not_failed(self) -> None:
        """A denied path read is evidence the owner may want; it is not a failure of the run."""
        rig = make_rig()
        rig.confinement.outcome = ExecutionOutcome(
            exit_status=0, stdout="", unreadable=("pid 4242",)
        )
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertIn(
            "paths of pid 4242 could not be read; it started after the worker",
            report.notes,
            msg="the identity and the reason are in the notes",
        )
        self.assertIsNone(report.problem, msg="and no problem code is raised")

    def test_unreadable_processes_are_written_to_the_sdk_log(self) -> None:
        """The owner reads the same fact in the log and in the report."""
        rig = make_rig()
        rig.confinement.outcome = ExecutionOutcome(
            exit_status=0, stdout="", unreadable=("pid 4242",)
        )
        rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(rig.residuals.calls, [(RUN_ID, ("pid 4242",))], msg="logged once")

    def test_a_run_without_unreadable_processes_writes_nothing_to_that_log(self) -> None:
        """No residual, no line."""
        rig = make_rig()
        rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertNotIn("residuals.log", rig.journal.events, msg="not called")

    def test_an_sdk_log_that_cannot_be_written_becomes_a_note_and_does_not_fail_the_run(
        self,
    ) -> None:
        """The report still ends the run; the failure of the log is in its notes."""
        rig = make_rig()
        rig.confinement.outcome = ExecutionOutcome(
            exit_status=0, stdout="", unreadable=("pid 4242",)
        )
        rig.residuals.failure = DecisionLogError("disk full")
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(report.state, RunState.TERMINAL, msg="the run ended")
        self.assertTrue(any("disk full" in note for note in report.notes), msg="and says why")

    def test_a_stop_request_gives_stopped(self) -> None:
        """A stopped run is STOPPED, not FAILED."""
        rig = make_rig()
        rig.confinement.outcome = ExecutionOutcome(exit_status=None, stdout="", stopped=True)
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(report.terminal_reason, TerminalReason.STOPPED, msg="reason")

    def test_the_reason_of_a_stop_is_a_note_of_the_report(self) -> None:
        """The caller who reads the report sees who stopped the run and why."""
        rig = make_rig()
        rig.stops.reason = "supervisor received SIGTERM"
        rig.confinement.outcome = ExecutionOutcome(exit_status=None, stdout="", stopped=True)
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertIn("stopped: supervisor received SIGTERM", report.notes, msg="stop reason note")

    def test_the_reason_of_a_stop_before_the_worker_started_is_a_note_too(self) -> None:
        """The early exit explains itself in the same words."""
        rig = make_rig()
        rig.stops.requested_now = True
        rig.stops.reason = "enough"
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertIn("stopped: enough", report.notes, msg="stop reason note")

    def test_a_log_that_cannot_be_written_during_the_run_stops_it_as_log_unavailable(self) -> None:
        """The poll asks the guard; the run is stopped, marked and ends with its own reason."""
        rig = make_rig()
        rig.guard.cause = "cannot write the work log /logs/run.log: No space left on device"
        rig.guard.asked_after_calls = 1  # the check before the launch still passed
        rig.confinement.stop_polled_true_after = 0
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(
            report.terminal_reason, TerminalReason.LOG_UNAVAILABLE, msg="the reason of the end"
        )
        self.assertIn("store.state STOPPING", rig.journal.events, msg="the run was marked STOPPING")
        self.assertTrue(
            any("No space left on device" in note for note in report.notes),
            msg="the report says why",
        )
        self.assertIn("store.finish LOG_UNAVAILABLE", rig.journal.events, msg="stored with it")

    def test_a_stop_asked_for_by_the_caller_wins_over_the_log(self) -> None:
        """A person's stop is STOPPED even when the log is also failing."""
        rig = make_rig()
        rig.guard.cause = "disk full"
        rig.guard.asked_after_calls = 1
        rig.stops.requested_from_call = 2
        rig.stops.reason = "enough"
        rig.confinement.stop_polled_true_after = 0
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(report.terminal_reason, TerminalReason.STOPPED, msg="the caller's stop")

    def test_a_log_that_is_unavailable_before_the_worker_starts_ends_the_run_without_it(
        self,
    ) -> None:
        """No worker process is started for a run that cannot be logged."""
        rig = make_rig()
        rig.guard.cause = "disk full"
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(
            report.terminal_reason, TerminalReason.LOG_UNAVAILABLE, msg="the reason of the end"
        )
        self.assertNotIn("confinement.run", rig.journal.events, msg="the worker never started")
        self.assertTrue(any("disk full" in note for note in report.notes), msg="and says why")

    def test_a_lost_launch_gives_launch_lost_and_cleans_up(self) -> None:
        """The worker never started: LAUNCH_LOST, proxy stopped, sandbox retired."""
        rig = make_rig()
        rig.confinement.launch_error = LaunchError("no sandbox-exec")
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(report.terminal_reason, TerminalReason.LAUNCH_LOST, msg="reason")
        self.assertIsNone(report.worker_exit_status, msg="no exit status")
        self.assertIn("no sandbox-exec", " ".join(report.notes), msg="cause is in the notes")
        self.assertIn("egress.stop", rig.journal.events, msg="proxy stopped")
        self.assertIn("workspace.retire", rig.journal.events, msg="workspace retired")

    def test_a_process_that_outlived_the_sweep_quarantines_the_run_and_keeps_the_sandbox(
        self,
    ) -> None:
        """A run with a survivor is held back, not ended: the slot and the sandbox stay."""
        rig = make_rig()
        rig.confinement.outcome = ExecutionOutcome(
            exit_status=0, stdout="{}", survivors=("pid 9",), unresolved=(LEFTOVER,)
        )
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(report.state, RunState.QUARANTINED, msg="the run is held back")
        self.assertIsNone(report.terminal_reason, msg="and has no end yet")
        self.assertEqual(report.survivors, ("pid 9",), msg="survivors reported")
        self.assertEqual(rig.store.finished, [], msg="nothing was stored as final")
        self.assertEqual(
            [survivors for _, survivors in rig.store.quarantined],
            [(LEFTOVER,)],
            msg="the survivors went to the store with the run",
        )
        self.assertEqual(rig.workspace.keep_sandbox_calls, [True], msg="sandbox kept")
        self.assertIn("CLEANUP_UNCERTAIN", " ".join(report.notes), msg="the problem is named")
        self.assertEqual(report.problem, "CLEANUP_UNCERTAIN", msg="and as a code")

    def test_a_cleanup_that_could_not_show_the_table_empty_quarantines_even_without_survivors(
        self,
    ) -> None:
        """No process was seen, but the look was never complete: that is not a clean end."""
        rig = make_rig()
        rig.confinement.outcome = ExecutionOutcome(
            exit_status=0, stdout="{}", cleanup_uncertain=True
        )
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(report.state, RunState.QUARANTINED, msg="held back")
        self.assertEqual(rig.store.finished, [], msg="nothing was stored as final")
        self.assertEqual(
            [survivors for _, survivors in rig.store.quarantined], [()], msg="with no survivors"
        )
        self.assertEqual(rig.workspace.keep_sandbox_calls, [True], msg="sandbox kept")
        self.assertIn(
            "the process table could not be shown empty",
            " ".join(report.notes),
            msg="and the note says why",
        )

    def test_the_kept_outcome_is_what_the_run_would_have_ended_as(self) -> None:
        """A worker that finished well is not recorded as failed because of a leftover."""
        rig = make_rig()
        rig.confinement.outcome = ExecutionOutcome(
            exit_status=0, stdout="{}", survivors=("pid 9",), unresolved=(LEFTOVER,)
        )
        rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        kept = rig.store.quarantined[0][0]
        self.assertEqual(kept.terminal_reason, TerminalReason.COMPLETED, msg="own outcome kept")
        self.assertEqual(kept.worker_exit_status, 0, msg="exit status kept")

    def test_a_limit_hit_stays_the_kept_outcome_of_a_quarantined_run(self) -> None:
        """The limit that stopped the worker is the reason it would end with."""
        rig = make_rig()
        rig.confinement.outcome = ExecutionOutcome(
            exit_status=-9,
            stdout="",
            survivors=("pid 9",),
            unresolved=(LEFTOVER,),
            limit_hit=LimitKind.MEMORY,
        )
        rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        kept = rig.store.quarantined[0][0]
        self.assertEqual(kept.terminal_reason, TerminalReason.RESOURCE_LIMIT, msg="reason kept")
        self.assertEqual(kept.limit_hit, LimitKind.MEMORY, msg="limit kept")

    def test_nothing_is_sealed_while_a_worker_process_is_still_alive(self) -> None:
        """M1: a live process could still swap files under the supervisor while it reads them."""
        rig = make_rig()
        rig.confinement.outcome = ExecutionOutcome(
            exit_status=0, stdout="{}", survivors=("pid 9",), unresolved=(LEFTOVER,)
        )
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertNotIn("workspace.seal", rig.journal.events, msg="the seal was skipped")
        self.assertIsNone(report.branch, msg="no result branch")
        self.assertIn("not sealed", " ".join(report.notes), msg="the note says why")

    def test_the_owner_lock_is_released_when_the_run_fails_unexpectedly(self) -> None:
        """A crash inside the use case must not leave the run looking owned."""
        rig = make_rig()

        def broken(*_args: object) -> None:
            message = "the end cannot be stored"
            raise RuntimeError(message)

        rig.store.finish = broken  # type: ignore[assignment, method-assign]
        with self.assertRaises(RuntimeError):
            rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(
            rig.journal.events[-2:], ["workspace.retire", "owner.release"], msg="order"
        )


class WatchFailureTests(unittest.TestCase):
    """A look at the account that cannot be recorded never leaves a run open."""

    def test_a_failed_look_before_the_launch_ends_the_run_without_a_worker(self) -> None:
        """Fail closed: the run is FAILED, the cause is a note, nothing was launched."""
        rig = make_rig()
        rig.watch.before_failure = RunStoreError("store is busy")
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(report.terminal_reason, TerminalReason.FAILED, msg="the run failed")
        self.assertNotIn("confinement.run", rig.journal.events, msg="no worker started")
        self.assertIn("store.finish FAILED", rig.journal.events, msg="the run was closed")
        self.assertIn("store is busy", " ".join(report.notes), msg="the cause is shown")
        self.assertEqual(
            rig.journal.events[-3:],
            ["workspace.retire", "owner.discard", "owner.release"],
            msg="cleaned up",
        )

    def test_a_look_before_the_launch_that_the_log_refuses_ends_the_run_as_log_unavailable(
        self,
    ) -> None:
        """The look is written to the work log first; a log that fails is the run's reason."""
        rig = make_rig()
        rig.watch.before_failure = DecisionLogError("disk full")
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(
            report.terminal_reason, TerminalReason.LOG_UNAVAILABLE, msg="the reason of the end"
        )
        self.assertNotIn("confinement.run", rig.journal.events, msg="no worker started")
        self.assertIn("disk full", " ".join(report.notes), msg="the cause is shown")

    def test_a_look_after_the_run_that_the_log_refuses_keeps_the_result_and_says_so(self) -> None:
        """The run ended; the look that could not be written is a note, never a crash."""
        rig = make_rig()
        rig.watch.after_failure = DecisionLogError("disk full")
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(report.terminal_reason, TerminalReason.COMPLETED, msg="result kept")
        self.assertIn("disk full", " ".join(report.notes), msg="the cause is shown")

    def test_a_look_after_the_run_that_the_work_log_refuses_keeps_the_result_and_says_so(
        self,
    ) -> None:
        """The look starts a confined command; a dead work log is a note, never a crash."""
        rig = make_rig()
        rig.watch.after_failure = WorkLogError("disk full")
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(report.terminal_reason, TerminalReason.COMPLETED, msg="result kept")
        self.assertIn("disk full", " ".join(report.notes), msg="the cause is shown")

    def test_a_look_before_the_launch_that_the_work_log_refuses_ends_the_run_as_log_unavailable(
        self,
    ) -> None:
        """No process can start without its record: the launch is refused for the log."""
        rig = make_rig()
        rig.watch.before_failure = WorkLogError("disk full")
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(
            report.terminal_reason, TerminalReason.LOG_UNAVAILABLE, msg="the reason of the end"
        )
        self.assertNotIn("confinement.run", rig.journal.events, msg="no worker started")

    def test_a_failed_look_after_the_run_keeps_the_result_and_says_so(self) -> None:
        """The worker already ran: its outcome is sealed and reported, with a note."""
        rig = make_rig()
        rig.watch.after_failure = RunStoreError("store is busy")
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(report.terminal_reason, TerminalReason.COMPLETED, msg="result kept")
        self.assertIn("store.finish COMPLETED", rig.journal.events, msg="the run was closed")
        self.assertIn("store is busy", " ".join(report.notes), msg="the cause is shown")


class ToolCallTests(unittest.TestCase):
    """The tool calls of the worker reach the log while it runs."""

    def test_the_calls_read_from_the_output_are_logged_for_the_run(self) -> None:
        """The sink the confinement is given feeds the stream and writes what it returns."""
        rig = make_rig()
        call = ToolCall("command", "ls", 0, "a", failed=False)
        rig.worker.stream = SpyToolStream([[call]])
        rig.confinement.output_chunks = ("line one\n",)
        rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(rig.tool_log.calls, [(RUN_ID, call)], msg="the call of the run is logged")
        self.assertEqual(rig.tool_log.unavailable_notes, [], msg="calls can be read, no note")

    def test_a_worker_whose_calls_cannot_be_read_says_so_once(self) -> None:
        """No stream means one note with the provider of the run, and no sink."""
        rig = make_rig()
        rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(
            [(run, worker) for run, worker, _reason in rig.tool_log.unavailable_notes],
            [(RUN_ID, ROUTING.provider)],
            msg="one note, naming the provider",
        )
        self.assertIsNone(rig.confinement.sink_seen, msg="nothing is fed when nothing can be read")

    def test_a_call_that_cannot_be_written_does_not_hide_the_calls_after_it(self) -> None:
        """The first failure is raised after every call of the chunk was tried."""
        rig = make_rig()
        bad = ToolCall("bad", "x", 0, "", failed=False)
        good = ToolCall("good", "y", 0, "", failed=False)
        rig.worker.stream = SpyToolStream([[bad, good]])
        rig.tool_log.fail_on = "bad"
        rig.confinement.output_chunks = ("x\n",)
        rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(
            [call.name for _run, call in rig.tool_log.calls], ["good"], msg="the next call is kept"
        )
        self.assertEqual(len(rig.confinement.sink_errors), 1, msg="the failure reaches the caller")


class SealWithoutLogTests(unittest.TestCase):
    """A run whose log died cannot start git to seal its result; it still ends, honestly."""

    def test_a_result_that_cannot_be_sealed_for_the_log_ends_the_run_with_a_note(self) -> None:
        """No branch is claimed, the run is TERMINAL, and the note names the log."""
        rig = make_rig()
        rig.workspace.seal_error = WorkLogError("cannot write the work log: disk full")
        report = rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)
        self.assertEqual(report.state, RunState.TERMINAL, msg="the run ended")
        self.assertIsNone(report.branch, msg="no branch is claimed")
        self.assertTrue(
            any(
                "result not sealed: the work log cannot be written" in note for note in report.notes
            ),
            msg="the note says why",
        )
