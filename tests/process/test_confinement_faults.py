"""Once the worker may have started, a fault is returned as part of the outcome, not raised.

Real processes. Each test injects one fault and asks what the caller is told and who is left.
"""

import unittest
from collections.abc import Callable
from unittest import mock

from agents_dispatcher.adapters.system import launcher_shim
from agents_dispatcher.adapters.system.disk_watch import DiskWatch
from agents_dispatcher.adapters.system.seatbelt_confinement import SeatbeltConfinement
from agents_dispatcher.application.containment import CleanupResult, ContainmentCleanup
from agents_dispatcher.application.errors import (
    LaunchError,
    ProcessStartError,
    RunStoreError,
    WorkLogError,
)
from agents_dispatcher.domain.attribution import RunFacts
from agents_dispatcher.domain.run import LimitKind, Limits
from tests.process.test_launcher_death import DIE, LAUNCHED, LauncherCase


def raising(error: Exception) -> Callable[..., None]:
    """Return a stand-in that only raises `error`."""

    def stand_in(*_args: object, **_kwargs: object) -> None:
        raise error

    return stand_in


class WatchFaultTests(LauncherCase):
    """The watch itself broke: nothing more is known about the worker's end."""

    def test_facts_that_cannot_be_read_hold_the_run_back(self) -> None:
        """Without the facts no sweep is possible, so nothing is shown empty."""
        fault = RunStoreError("the other runs cannot be listed")
        with mock.patch.object(SeatbeltConfinement, "_facts", raising(fault)):
            outcome = self.execute("pass")
        self.assertIn("cannot be listed", outcome.observation_lost or "", msg="the loss is named")
        self.assertTrue(outcome.cleanup_uncertain, msg="the run is held back")
        self.assertIn("cannot be listed", " ".join(outcome.faults), msg="and the fault is kept")

    def test_a_disk_watch_that_cannot_start_is_a_lost_observation(self) -> None:
        """The worker is swept all the same."""
        fault = RuntimeError("no thread")
        with mock.patch.object(DiskWatch, "start", raising(fault)):
            outcome = self.execute("import time; time.sleep(60)")
        self.assertIn("no thread", outcome.observation_lost or "", msg="the loss is named")
        self.assertEqual(outcome.unresolved, (), msg="nobody is left")
        self.assertFalse(outcome.cleanup_uncertain, msg="and the sweep showed it")

    def test_a_stop_poll_that_fails_is_a_lost_observation(self) -> None:
        """The first error is the reason; the worker and its child are ended."""

        def poll() -> bool:
            if self.pids.exists():
                message = "the store is gone"
                raise RunStoreError(message)
            return False

        outcome = self.execute(self.worker(), should_stop=poll)
        self.assertIn("the store is gone", outcome.observation_lost or "", msg="the loss")
        self.assertIsNone(outcome.log_unavailable, msg="not a fault of the log")
        self.assertIsNone(outcome.exit_status, msg="no status is claimed")
        self.assertEqual(self.running(), [], msg="the worker and its child are gone")

    def test_a_watch_broken_by_the_work_log_names_the_log(self) -> None:
        """The caller tells it as an unavailable log, not as a lost observation."""

        def poll() -> bool:
            message = "disk full"
            raise WorkLogError(message)

        outcome = self.execute("import time; time.sleep(60)", should_stop=poll)
        self.assertEqual(outcome.log_unavailable, "disk full", msg="the cause")
        self.assertIsNone(outcome.observation_lost, msg="one reason only")


class NotStartedFaultTests(LauncherCase):
    """Before the launcher has the specification, a fault is a launch error."""

    def test_a_brief_that_cannot_be_written_is_a_launch_error(self) -> None:
        """A full disk before anything runs."""
        fault = OSError("no space left")
        with (
            mock.patch.object(SeatbeltConfinement, "_prepare_logs", raising(fault)),
            self.assertRaisesRegex(LaunchError, "no space left", msg="told as not started"),
        ):
            self.execute("pass")

    def test_a_launch_error_after_the_launcher_started_carries_what_failed_with_it(
        self,
    ) -> None:
        """The sandbox of such a run is removed, so the notes in it are not enough."""
        stop = DiskWatch.stop

        def stop_then_fail(watch: DiskWatch) -> None:
            stop(watch)
            message = "the walk would not stop"
            raise OSError(message)

        with (
            mock.patch.object(launcher_shim, "__file__", self.shim_that(LAUNCHED, DIE)),
            mock.patch.object(DiskWatch, "stop", stop_then_fail),
            self.assertRaisesRegex(LaunchError, "would not stop", msg="the fault is carried"),
        ):
            self.execute("pass")

    def test_a_look_that_cannot_be_recorded_still_reaps_the_launcher(self) -> None:
        """The reports of the stop are read before the launcher is reaped."""
        reap = SeatbeltConfinement._reap  # noqa: SLF001 - the step that must still run
        reaped: list[bool] = []

        def seen(*args: object) -> None:
            reaped.append(True)
            reap(*args)  # type: ignore[arg-type]

        fault = OSError("the pipe broke")
        with (
            mock.patch.object(SeatbeltConfinement, "_drain", raising(fault)),
            mock.patch.object(SeatbeltConfinement, "_reap", seen),
        ):
            outcome = self.execute("print('done')")
        self.assertTrue(reaped, msg="the launcher was waited for")
        self.assertIn("the pipe broke", " ".join(outcome.faults), msg="and the fault is told")


class EndingFaultTests(LauncherCase):
    """The watch saw the end; a later fault is told beside it."""

    def assert_a_clean_exit_with(self, fault: str, patch: "mock._patch[object]") -> None:
        """Run a worker that ends well under `patch`; the exit stays, the fault is told."""
        with patch:
            outcome = self.execute("print('done')")
        self.assertEqual(outcome.exit_status, 0, msg="the status the watch saw")
        self.assertIsNone(outcome.observation_lost, msg="nothing was lost")
        self.assertIn(fault, " ".join(outcome.faults), msg="the fault is told")

    def test_a_disk_watch_that_will_not_stop_is_a_note(self) -> None:
        """The first ending step fails; the others still run."""
        stop = DiskWatch.stop

        def stop_then_fail(watch: DiskWatch) -> None:
            stop(watch)
            message = "the walk would not stop"
            raise OSError(message)

        self.assert_a_clean_exit_with(
            "would not stop", mock.patch.object(DiskWatch, "stop", stop_then_fail)
        )

    def test_a_launcher_that_is_not_reaped_after_a_time_limit_keeps_the_limit(self) -> None:
        """The proven way to lose the reason of a run: the limit stays the reason."""
        reap = SeatbeltConfinement._reap  # noqa: SLF001 - the step that failed under load

        def reap_late(*args: object) -> None:
            reap(*args)  # type: ignore[arg-type]
            message = "the process did not end in time"
            raise ProcessStartError(message)

        with mock.patch.object(SeatbeltConfinement, "_reap", reap_late):
            limits = Limits(hard_s=2.0, memory_bytes=2**31)
            outcome = self.execute(self.worker(), limits=limits)
        self.assertEqual(outcome.limit_hit, LimitKind.TIME, msg="the reason is kept")
        self.assertIn("did not end in time", " ".join(outcome.faults), msg="the fault is told")
        self.assertEqual(self.running(), [], msg="the worker and its child are gone")

    def test_a_sweep_that_fails_keeps_the_exit_and_holds_the_run_back(self) -> None:
        """Nothing was shown empty."""
        fault = OSError("the table is gone")
        with mock.patch.object(ContainmentCleanup, "run", raising(fault)):
            outcome = self.execute("print('done')")
        self.assertEqual(outcome.exit_status, 0, msg="the status the watch saw")
        self.assertTrue(outcome.cleanup_uncertain, msg="the run is held back")

    def test_an_output_that_cannot_be_read_is_said_and_not_invented(self) -> None:
        """Something other than the worker, which cannot, leaves a folder in the output's place."""
        output = self.sandbox / "logs" / "stdout.txt"
        real = ContainmentCleanup.run

        def sweep_then_replace(cleanup: ContainmentCleanup, facts: RunFacts) -> CleanupResult:
            result = real(cleanup, facts)
            output.unlink()
            output.mkdir()
            return result

        with mock.patch.object(ContainmentCleanup, "run", sweep_then_replace):
            outcome = self.execute("print('said')")
        self.assertEqual(outcome.exit_status, 0, msg="the status the watch saw")
        self.assertTrue(outcome.output_unread, msg="the result could not be read")
        self.assertEqual(outcome.stdout, "", msg="and none is made up")


if __name__ == "__main__":
    unittest.main()
