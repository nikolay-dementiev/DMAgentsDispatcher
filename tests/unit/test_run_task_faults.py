"""A run always ends with its true reason, whatever fails around the worker (RunTask)."""

import unittest
from collections.abc import Callable
from dataclasses import replace
from unittest import mock

from agents_dispatcher.application.errors import (
    DecisionLogError,
    RunStoreError,
    WorkLogError,
    WorkspaceError,
)
from agents_dispatcher.application.ports import ExecutionOutcome
from agents_dispatcher.domain.retention import KeptReason
from agents_dispatcher.domain.run import (
    LimitKind,
    RunReport,
    RunState,
    Survivor,
    TerminalReason,
)
from tests.support.routing import ROUTING
from tests.support.run_spies import RUN_ID
from tests.unit.test_run_task import SPEC, SUPERVISOR, Rig, make_rig

GONE = "the store is gone"
NO_DISK = "disk full"
FINISHED = ExecutionOutcome(exit_status=0, stdout="{}")


def refusing(error: Exception, *, when: object = None) -> Callable[..., None]:
    """Return a stand-in that raises `error`, only for calls that carry `when` if it is given."""

    def stand_in(*args: object, **_kwargs: object) -> None:
        if when is None or when in args:
            raise error

    return stand_in


class RunCase(unittest.TestCase):
    """One run over spies."""

    def setUp(self) -> None:
        """Build the rig."""
        self.rig: Rig = make_rig()

    def supervise(self) -> RunReport:
        """Run the task."""
        return self.rig.task.supervise(SPEC, RUN_ID, SUPERVISOR, ROUTING)

    def outcome_is(self, outcome: ExecutionOutcome) -> None:
        """Make the confinement return `outcome`."""
        self.rig.confinement.outcome = outcome

    def assert_noted(self, report: RunReport, text: str) -> None:
        """Assert that some note of the report holds `text`."""
        self.assertTrue(any(text in note for note in report.notes), msg=f"{text}: {report.notes}")

    def assert_folder_kept(self, report: RunReport) -> None:
        """Assert that the sandbox stays and the report says where it is."""
        self.assertEqual(self.rig.workspace.keep_sandbox_calls, [True], msg="the folder stays")
        self.assert_noted(report, "the run folder is kept: ")


class StuckSandboxTests(RunCase):
    """A sandbox that cannot be removed is told in the log; the run ends as it ended."""

    REFUSED = "Permission denied"

    def stuck(self, error: Exception) -> RunReport:
        """Supervise a finished run whose sandbox refuses to go."""
        self.outcome_is(FINISHED)
        self.rig.workspace.retire_error = error
        return self.supervise()

    def test_the_end_of_the_run_stays_and_the_log_names_the_folder(self) -> None:
        """Nothing fails after the run is over."""
        errors = (PermissionError(13, self.REFUSED), WorkspaceError("git says no"))
        for error, why in zip(errors, ("Permission denied", "git says no"), strict=True):
            with self.subTest(error=type(error).__name__):
                self.rig = make_rig()
                report = self.stuck(error)
                self.assertEqual(report.terminal_reason, TerminalReason.COMPLETED, msg="end")
                (run_id, folder, reason), *rest = self.rig.residuals.folders
                self.assertEqual((run_id, rest), (RUN_ID, []), msg="told once")
                self.assertTrue(folder.endswith(RUN_ID.sandbox_name), msg=folder)
                self.assertIn(why, reason, msg="why")

    def test_the_reason_names_the_file_and_what_could_not_be_changed(self) -> None:
        """Without both, nobody can tell what to look at."""
        error = PermissionError(13, self.REFUSED, "/runs/x/locked-file")
        error.add_note("access list: refused")
        self.stuck(error)
        reason = self.rig.residuals.folders[0][2]
        self.assertIn("locked-file", reason, msg="the file")
        self.assertIn("access list: refused", reason, msg="the step")

    def test_a_log_that_cannot_take_it_is_not_silent(self) -> None:
        """With no place to tell it, the failure goes to the supervisor's last boundary."""
        self.rig.residuals.failure = DecisionLogError(NO_DISK)
        with self.assertRaisesRegex(DecisionLogError, NO_DISK):
            self.stuck(PermissionError(13, self.REFUSED))


class UndeliveredResultTests(RunCase):
    """A finished write task whose result is not on its branch has not delivered it."""

    def seal_fails(self, error: Exception) -> RunReport:
        """Supervise with a seal that raises `error`."""
        with mock.patch.object(self.rig.workspace, "seal", refusing(error)):
            return self.supervise()

    def test_a_seal_that_fails_makes_the_run_failed_and_keeps_the_work(self) -> None:
        """Never COMPLETED, and the worktree stays."""
        report = self.seal_fails(WorkspaceError("git cannot write the tree"))
        self.assertEqual(report.terminal_reason, TerminalReason.FAILED, msg="reason")
        self.assert_noted(report, "result not sealed: git cannot write the tree")
        self.assert_folder_kept(report)
        self.assertNotIn("worker made no changes", report.notes, msg="one sentence on the result")

    def test_a_seal_that_fails_for_the_log_names_the_log(self) -> None:
        """The dead log is the reason."""
        report = self.seal_fails(WorkLogError(NO_DISK))
        self.assertEqual(report.terminal_reason, TerminalReason.LOG_UNAVAILABLE, msg="reason")
        self.assert_folder_kept(report)

    def test_a_limit_stays_the_reason_when_the_seal_fails(self) -> None:
        """The limit is what ended the run."""
        self.outcome_is(ExecutionOutcome(exit_status=None, stdout="", limit_hit=LimitKind.TIME))
        report = self.seal_fails(WorkspaceError("git failed"))
        self.assertEqual(report.terminal_reason, TerminalReason.RESOURCE_LIMIT, msg="reason")
        self.assert_noted(report, "result not sealed: ")

    def test_a_stop_stays_the_reason_when_the_seal_fails(self) -> None:
        """So does a stop."""
        self.outcome_is(ExecutionOutcome(exit_status=None, stdout="", stopped=True))
        report = self.seal_fails(WorkspaceError("git failed"))
        self.assertEqual(report.terminal_reason, TerminalReason.STOPPED, msg="reason")


class NotStartedTests(RunCase):
    """A fault before the start ends the run as FAILED with the cause."""

    def assert_refused(self, report: RunReport, cause: str) -> None:
        """TERMINAL, FAILED, the cause in a note, the empty sandbox removed."""
        self.assertEqual(report.state, RunState.TERMINAL, msg="the run ended")
        self.assertEqual(report.terminal_reason, TerminalReason.FAILED, msg="reason")
        self.assert_noted(report, cause)
        self.assertEqual(self.rig.workspace.keep_sandbox_calls, [False], msg="nothing to keep")
        self.assertNotIn("confinement.run", self.rig.journal.events, msg="nothing was started")

    def test_a_workspace_that_cannot_be_recorded(self) -> None:
        """`record_workspace` fails."""
        failing = refusing(RunStoreError(GONE))
        with mock.patch.object(self.rig.store, "record_workspace", failing):
            self.assert_refused(self.supervise(), GONE)

    def test_a_state_that_cannot_be_set_to_running(self) -> None:
        """`set_state(RUNNING)` fails."""
        failing = refusing(RunStoreError(GONE), when=RunState.RUNNING)
        with mock.patch.object(self.rig.store, "set_state", failing):
            self.assert_refused(self.supervise(), GONE)
        self.assertIn("egress.stop", self.rig.journal.events, msg="the proxy is stopped")

    def test_a_proxy_that_cannot_start(self) -> None:
        """`egress.start` fails."""
        with mock.patch.object(self.rig.egress, "start", refusing(OSError("no free port"))):
            self.assert_refused(self.supervise(), "no free port")

    def test_a_command_that_cannot_be_built(self) -> None:
        """`worker.command` fails."""
        with mock.patch.object(self.rig.worker, "command", refusing(OSError("no home"))):
            self.assert_refused(self.supervise(), "no home")

    def test_a_worker_version_that_cannot_be_read(self) -> None:
        """The adapter raises before anything of the worker exists."""
        self.rig.worker.version_error = RuntimeError("--version timed out")
        self.assert_refused(self.supervise(), "--version timed out")

    def test_a_refused_launch_still_tells_what_the_proxy_did(self) -> None:
        """A second fault is not lost behind the first."""
        with (
            mock.patch.object(self.rig.worker, "command", refusing(OSError("no home"))),
            mock.patch.object(self.rig.egress, "stop", refusing(OSError("still open"))),
        ):
            report = self.supervise()
        self.assert_noted(report, "no home")
        self.assert_noted(report, "still open")

    def test_a_store_that_refuses_the_end_too_leaves_the_run_unfinished_and_kept(self) -> None:
        """Then the orphan sweep tells it; the sandbox stays."""
        with (
            mock.patch.object(self.rig.store, "record_workspace", refusing(RunStoreError(GONE))),
            mock.patch.object(self.rig.store, "finish", refusing(RunStoreError(GONE))),
            self.assertRaises(RunStoreError, msg="the supervisor ends with the error"),
        ):
            self.supervise()
        self.assertEqual(self.rig.workspace.keep_sandbox_calls, [True], msg="the folder stays")


class UnreadStopTests(RunCase):
    """A store that cannot be asked about a stop does not take the end of the run away."""

    def test_a_reason_of_a_stop_that_cannot_be_read_is_a_note(self) -> None:
        """The run stays STOPPED."""
        self.outcome_is(ExecutionOutcome(exit_status=None, stdout="", stopped=True))
        with mock.patch.object(self.rig.stops, "stop_reason", refusing(RunStoreError(GONE))):
            report = self.supervise()
        self.assertEqual(report.terminal_reason, TerminalReason.STOPPED, msg="reason")
        self.assert_noted(report, GONE)

    def test_a_stop_before_the_launch_that_cannot_be_marked_is_still_a_stop(self) -> None:
        """The passing state is not needed to end the run."""
        self.rig.stops.requested_now = True
        failing = refusing(RunStoreError(GONE), when=RunState.STOPPING)
        with mock.patch.object(self.rig.store, "set_state", failing):
            report = self.supervise()
        self.assertEqual(report.terminal_reason, TerminalReason.STOPPED, msg="reason")
        self.assert_noted(report, GONE)

    def test_a_stop_request_that_cannot_be_read_before_the_launch_refuses_it(self) -> None:
        """Nothing is started while a stop may be waiting."""
        with mock.patch.object(self.rig.stops, "stop_requested", refusing(RunStoreError(GONE))):
            report = self.supervise()
        self.assertEqual(report.terminal_reason, TerminalReason.FAILED, msg="reason")
        self.assertNotIn("confinement.run", self.rig.journal.events, msg="nothing was started")


class KeptReasonTests(RunCase):
    """The end of a run says why its folder was kept."""

    def kept(self) -> KeptReason | None:
        """Return the reason stored with the end."""
        return self.rig.store.finished[-1].kept_reason

    def test_a_clean_end_keeps_nothing(self) -> None:
        """No reason without a kept folder."""
        self.supervise()
        self.assertIsNone(self.kept(), msg="nothing kept")

    def test_output_that_was_not_read(self) -> None:
        """The result is delivered; the folder stays for the output."""
        self.outcome_is(ExecutionOutcome(exit_status=0, stdout="", output_unread=True))
        self.supervise()
        self.assertEqual(self.kept(), KeptReason.OUTPUT_UNREAD, msg="unread")

    def test_a_result_that_could_not_be_delivered(self) -> None:
        """It outranks unread output: the folder may be the only copy."""
        self.outcome_is(ExecutionOutcome(exit_status=0, stdout="", output_unread=True))
        with mock.patch.object(self.rig.workspace, "seal", refusing(OSError("disk full"))):
            self.supervise()
        self.assertEqual(self.kept(), KeptReason.NOT_DELIVERED, msg="not delivered")


class UnexpectedBeforeStartTests(RunCase):
    """Before the start, an error of any type refuses the run with its cause."""

    def assert_refused_for(self, report: RunReport, cause: str) -> None:
        """FAILED with the cause in a note, and no worker."""
        self.assertEqual(report.terminal_reason, TerminalReason.FAILED, msg="reason")
        self.assert_noted(report, cause)
        self.assertNotIn("confinement.run", self.rig.journal.events, msg="nothing was started")

    def test_a_workspace_that_cannot_be_prepared_for_a_full_disk(self) -> None:
        """The folder of the sandbox cannot be made."""
        with mock.patch.object(self.rig.workspace, "prepare", refusing(OSError("disk is full"))):
            self.assert_refused_for(self.supervise(), "disk is full")

    def test_what_could_not_be_undone_after_a_failed_prepare_is_told(self) -> None:
        """The adapter adds it to the first error."""
        error = WorkspaceError("worktree add failed")
        error.add_note("the folder /state/x could not be removed")
        with mock.patch.object(self.rig.workspace, "prepare", refusing(error)):
            report = self.supervise()
        self.assert_noted(report, "worktree add failed")
        self.assert_noted(report, "/state/x could not be removed")

    def test_a_record_of_the_workspace_that_fails_in_an_unexpected_way(self) -> None:
        """Not only the store's own error."""
        failing = refusing(OSError("no row"))
        with mock.patch.object(self.rig.store, "record_workspace", failing):
            self.assert_refused_for(self.supervise(), "no row")

    def test_a_stop_request_that_fails_in_an_unexpected_way(self) -> None:
        """Nothing is started while a stop may be waiting."""
        failing = refusing(ValueError("bad row"))
        with mock.patch.object(self.rig.stops, "stop_requested", failing):
            self.assert_refused_for(self.supervise(), "bad row")

    def test_a_log_that_cannot_be_checked(self) -> None:
        """The guard itself fails."""
        guard = self.rig.task._log_guard  # noqa: SLF001 - the collaborator that fails
        with mock.patch.object(guard, "unavailable", refusing(OSError("guard broke"))):
            self.assert_refused_for(self.supervise(), "guard broke")

    def test_a_look_at_the_account_that_fails_in_an_unexpected_way(self) -> None:
        """Before the launch."""
        watch = self.rig.task._watch  # noqa: SLF001 - the collaborator that fails
        with mock.patch.object(watch, "before_launch", refusing(OSError("look broke"))):
            self.assert_refused_for(self.supervise(), "look broke")


class UnexpectedAfterWorkerTests(RunCase):
    """After the worker, an error of any type is a note or a failed delivery."""

    def assert_ended(self, report: RunReport, reason: TerminalReason, note: str) -> None:
        """Assert that the run keeps its reason and tells what failed."""
        self.assertEqual(report.state, RunState.TERMINAL, msg="the run ended")
        self.assertEqual(report.terminal_reason, reason, msg="reason")
        self.assert_noted(report, note)

    def test_a_look_at_the_account_after_the_run(self) -> None:
        """The result is still sealed."""
        watch = self.rig.task._watch  # noqa: SLF001 - the collaborator that fails
        with mock.patch.object(watch, "after_run", refusing(OSError("look broke"))):
            report = self.supervise()
        self.assert_ended(report, TerminalReason.COMPLETED, "look broke")
        self.assertIn("workspace.seal", self.rig.journal.events, msg="sealed")

    def test_a_state_that_fails_in_an_unexpected_way(self) -> None:
        """A passing state."""
        failing = refusing(OSError("odd store"), when=RunState.FINALIZING)
        with mock.patch.object(self.rig.store, "set_state", failing):
            self.assert_ended(self.supervise(), TerminalReason.COMPLETED, "odd store")

    def test_a_reason_of_a_stop_that_fails_in_an_unexpected_way(self) -> None:
        """The run stays STOPPED."""
        self.outcome_is(ExecutionOutcome(exit_status=None, stdout="", stopped=True))
        with mock.patch.object(self.rig.stops, "stop_reason", refusing(ValueError("bad row"))):
            self.assert_ended(self.supervise(), TerminalReason.STOPPED, "bad row")

    def test_a_list_of_unreadable_processes_that_cannot_be_written(self) -> None:
        """The SDK log fails in an unexpected way."""
        self.outcome_is(ExecutionOutcome(exit_status=0, stdout="{}", unreadable=("x",)))
        residuals = self.rig.task._residuals  # noqa: SLF001 - the collaborator that fails
        with mock.patch.object(residuals, "unreadable", refusing(OSError("log broke"))):
            self.assert_ended(self.supervise(), TerminalReason.COMPLETED, "log broke")

    def test_a_seal_that_fails_in_an_unexpected_way_is_a_failed_delivery(self) -> None:
        """The work stays in the kept folder."""
        with mock.patch.object(self.rig.workspace, "seal", refusing(ValueError("odd name"))):
            report = self.supervise()
        self.assert_ended(report, TerminalReason.FAILED, "odd name")
        self.assert_folder_kept(report)

    def test_a_worker_that_failed_stays_failed_when_the_log_dies_at_the_seal(self) -> None:
        """The watch had seen the worker fail; the log is a note."""
        self.outcome_is(ExecutionOutcome(exit_status=1, stdout="{}"))
        self.rig.worker.outcome = replace(self.rig.worker.outcome, succeeded=False)
        with mock.patch.object(self.rig.workspace, "seal", refusing(WorkLogError("disk full"))):
            report = self.supervise()
        self.assert_ended(report, TerminalReason.FAILED, "disk full")
        self.assert_folder_kept(report)


class AfterTheWorkerTests(RunCase):
    """A fault after the worker is a note; the reason stays."""

    def test_a_proxy_that_will_not_stop(self) -> None:
        """`egress.stop` fails."""
        with mock.patch.object(self.rig.egress, "stop", refusing(OSError("still open"))):
            report = self.supervise()
        self.assertEqual(report.terminal_reason, TerminalReason.COMPLETED, msg="reason")
        self.assert_noted(report, "still open")

    def test_a_state_that_cannot_be_set_to_stopping_does_not_hinder_the_stop(self) -> None:
        """The stop proceeds and is the reason."""
        self.rig.stops.requested_from_call = 2  # not before the launch, then at every scan
        self.rig.confinement.stop_polled_true_after = 0
        failing = refusing(RunStoreError(GONE), when=RunState.STOPPING)
        with mock.patch.object(self.rig.store, "set_state", failing):
            report = self.supervise()
        self.assertEqual(report.terminal_reason, TerminalReason.STOPPED, msg="reason")
        self.assert_noted(report, GONE)

    def test_a_state_that_cannot_be_set_to_finalizing(self) -> None:
        """The end is still stored."""
        failing = refusing(RunStoreError(GONE), when=RunState.FINALIZING)
        with mock.patch.object(self.rig.store, "set_state", failing):
            report = self.supervise()
        self.assertEqual(report.terminal_reason, TerminalReason.COMPLETED, msg="reason")
        self.assert_noted(report, GONE)

    def test_a_verdict_that_cannot_be_read_is_a_failed_run_with_the_folder_kept(self) -> None:
        """`worker.parse` raises."""
        with mock.patch.object(self.rig.worker, "parse", refusing(ValueError("bad output"))):
            report = self.supervise()
        self.assertEqual(report.terminal_reason, TerminalReason.FAILED, msg="reason")
        self.assert_noted(report, "bad output")
        self.assert_folder_kept(report)

    def test_an_output_that_was_not_read_is_not_a_success(self) -> None:
        """Even when the worker exited 0."""
        self.outcome_is(ExecutionOutcome(exit_status=0, stdout="", output_unread=True))
        report = self.supervise()
        self.assertEqual(report.terminal_reason, TerminalReason.FAILED, msg="reason")
        self.assert_folder_kept(report)

    def test_the_faults_of_the_confinement_are_notes_beside_the_true_reason(self) -> None:
        """A clean exit with a fault while ending stays COMPLETED."""
        self.outcome_is(ExecutionOutcome(exit_status=0, stdout="{}", faults=("reap failed",)))
        report = self.supervise()
        self.assertEqual(report.terminal_reason, TerminalReason.COMPLETED, msg="reason")
        self.assert_noted(report, "reap failed")

    def test_a_watch_broken_by_the_log_ends_as_log_unavailable(self) -> None:
        """Before a lost observation, after a limit."""
        self.outcome_is(ExecutionOutcome(exit_status=None, stdout="", log_unavailable=NO_DISK))
        report = self.supervise()
        self.assertEqual(report.terminal_reason, TerminalReason.LOG_UNAVAILABLE, msg="reason")
        self.assert_noted(report, f"the work log cannot be written: {NO_DISK}")

    def test_a_limit_comes_before_a_broken_log(self) -> None:
        """The precedence of the reasons."""
        self.outcome_is(
            ExecutionOutcome(
                exit_status=None, stdout="", limit_hit=LimitKind.TIME, log_unavailable=NO_DISK
            )
        )
        reason = self.supervise().terminal_reason
        self.assertEqual(reason, TerminalReason.RESOURCE_LIMIT, msg="reason")

    def test_a_held_run_names_its_folder(self) -> None:
        """A quarantined run keeps the sandbox, and the report says where."""
        left = Survivor(pid=9, start_time=1000.0, sources=("group",))
        self.outcome_is(
            ExecutionOutcome(exit_status=0, stdout="{}", unresolved=(left,), cleanup_uncertain=True)
        )
        self.assert_folder_kept(self.supervise())

    def test_a_held_run_with_nobody_seen_does_not_claim_a_live_process(self) -> None:
        """The table could not be shown empty; no survivor is named."""
        self.outcome_is(ExecutionOutcome(exit_status=0, stdout="{}", cleanup_uncertain=True))
        report = self.supervise()
        self.assert_noted(report, "result not sealed: the run could not be shown empty")

    def test_an_end_that_cannot_be_stored_keeps_the_sandbox(self) -> None:
        """`finish` fails: the result is still in the folder."""
        with (
            mock.patch.object(self.rig.store, "finish", refusing(RunStoreError(GONE))),
            self.assertRaises(RunStoreError, msg="the supervisor ends with the error"),
        ):
            self.supervise()
        self.assertEqual(self.rig.workspace.keep_sandbox_calls, [True], msg="the folder stays")

    def test_an_error_the_confinement_should_never_raise_keeps_the_sandbox(self) -> None:
        """The run stays unfinished for the orphan sweep; nothing of the worker is lost."""
        failing = refusing(RuntimeError("not in the contract"))
        with (
            mock.patch.object(self.rig.confinement, "run", failing),
            self.assertRaises(RuntimeError, msg="the supervisor ends with the error"),
        ):
            self.supervise()
        self.assertEqual(self.rig.workspace.keep_sandbox_calls, [True], msg="the folder stays")

    def test_a_clean_run_removes_its_sandbox(self) -> None:
        """The default turned round must not keep everything."""
        self.outcome_is(FINISHED)
        report = self.supervise()
        self.assertEqual(self.rig.workspace.keep_sandbox_calls, [False], msg="removed")
        self.assertFalse(any("run folder" in note for note in report.notes), msg="not named")


if __name__ == "__main__":
    unittest.main()
