"""A worker does not outlive a launcher shim that is gone, and a failed watch is still swept.

Real processes: the worker and a child of it in a session of its own wait at a gate, so only the
code under test can end them before the test does.
"""

import os
import signal
import sys
import textwrap
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from agents_dispatcher.adapters.system import launcher_shim
from agents_dispatcher.adapters.system.disk_watch import DiskWatch
from agents_dispatcher.adapters.system.output_tail import OutputTail
from agents_dispatcher.adapters.system.process_table import LibprocProcessTable
from agents_dispatcher.adapters.system.seatbelt_confinement import SeatbeltConfinement
from agents_dispatcher.adapters.system.seatbelt_profile import CLAUDE_CODE, ProviderProfile
from agents_dispatcher.application.errors import LaunchError
from agents_dispatcher.application.ports import OutputDigest, ProcessIdentity, ProcessSpec
from agents_dispatcher.domain.process import ProcessBasics
from tests.process.test_seatbelt_confinement import KILL_WAIT_S, TERM_GRACE_S, ConfinementCase
from tests.support.confinement_kit import real_confinement
from tests.support.process_kit import NullLedger

REPORTED = '    _report(f"STARTED {worker.pid}")\n'
LAUNCHED = "worker = _launch(spec)\n"
DIE = "os.kill(os.getpid(), signal.SIGKILL)\n"


class BlindTable(LibprocProcessTable):
    """A table that cannot be listed: every look is incomplete and finds nothing."""

    def listing(self) -> list[int] | None:
        """Refuse the listing."""
        return None


class StartSeen(NullLedger):
    """Remembers that the supervisor has read the worker's start."""

    seen = False
    at_end: Callable[[], list[int]] = list
    left_at_end: list[int] | None = None

    def started(
        self, spec: ProcessSpec, process_id: str, pid: int, start_time_s: float | None
    ) -> None:
        """Note that `STARTED` was read."""
        del spec, process_id, pid, start_time_s
        self.seen = True

    def ended(  # noqa: PLR0913 - mirrors the port signature
        self,
        spec: ProcessSpec,
        process_id: str,
        *,
        returncode: int | None,
        signal: int | None,
        duration_s: float,
        output: OutputDigest | None,
    ) -> None:
        """Note who of the run was still there when the worker's end was written."""
        del process_id, returncode, signal, duration_s, output
        if spec.component == "worker":
            self.left_at_end = self.at_end()


def wait_until(condition: Callable[[], bool], bound_s: float = 60.0) -> None:
    """Poll until the condition holds; a hang fails the test."""
    deadline = time.monotonic() + bound_s
    while not condition():
        if time.monotonic() > deadline:
            message = "the worker did not come up"
            raise AssertionError(message)
        time.sleep(0.01)


class RefusingIdentities(list[ProcessIdentity]):
    """A store that cannot take the worker's identity, once the worker is surely running."""

    def __init__(self, running: Path) -> None:
        """Keep the file the worker writes when it runs."""
        super().__init__()
        self._running = running

    def append(self, identity: ProcessIdentity) -> None:
        """Wait for the worker, then fail."""
        del identity
        wait_until(self._running.exists)
        message = "the identity cannot be stored"
        raise RuntimeError(message)


class LauncherCase(ConfinementCase):
    """A worker with a child of its own that both wait at a gate."""

    def setUp(self) -> None:
        """Release the gate after the test, so nothing is left even on a failed test."""
        super().setUp()
        self.gate = self.sandbox / "release"
        self.pids = self.sandbox / "pids.txt"
        self.ledger = StartSeen()
        self.killed: list[int] = []
        self.addCleanup(self.gate.touch)

    def confinement(
        self, *, denied: tuple[str, ...] = (), provider: ProviderProfile = CLAUDE_CODE
    ) -> SeatbeltConfinement:
        """Build the confinement under test over the ledger that sees the start."""
        return real_confinement(
            interpreter=sys.executable,
            provider=provider,
            term_grace_s=TERM_GRACE_S,
            kill_wait_s=KILL_WAIT_S,
            denied=denied,
            table=self.table,
            knobs=self.knobs,
            ledger=self.ledger,
        )

    def worker(self) -> str:
        """Return the code of the worker."""
        held = textwrap.dedent(
            f"""
            import pathlib, time
            gate = pathlib.Path({str(self.gate)!r})
            for _ in range(1200):
                if gate.exists() or not gate.parent.exists():
                    break
                time.sleep(0.05)
            """
        )
        return textwrap.dedent(
            f"""
            import os, pathlib, subprocess, sys
            child = subprocess.Popen([sys.executable, "-B", "-c", {held!r}], start_new_session=True)
            pids = pathlib.Path({str(self.pids)!r})
            pids.with_suffix(".new").write_text(f"{{os.getpid()}} {{child.pid}}")
            pids.with_suffix(".new").replace(pids)
            exec({held!r})
            """
        )

    def running(self) -> list[int]:
        """Return the pids of the worker and its child that are still there."""
        return [
            int(pid)
            for pid in self.pids.read_text(encoding="utf-8").split()
            if isinstance(self.table.basics(int(pid)), ProcessBasics)
        ]

    def notes(self) -> str:
        """Return the supervisor notes of the run."""
        path = self.sandbox / "logs" / "supervisor.txt"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def kill_the_launcher(self) -> bool:
        """Kill the launcher once, when its worker is known to run; never ask for a stop."""
        if not self.killed and self.ledger.seen and self.pids.exists():
            self.killed.append(self.started[0].pgid)
            os.kill(self.killed[0], signal.SIGKILL)
        return False

    def waiting_death(self) -> str:
        """Return a shim step that waits for the worker and then dies without reporting it."""
        return (
            f"    for _ in range(6000):\n        if os.path.exists({str(self.pids)!r}):\n"
            f"            break\n        time.sleep(0.01)\n    {DIE}"
        )

    def shim_that(self, old: str, new: str) -> str:
        """Write a copy of the launcher shim with one step replaced and return its path."""
        source = Path(launcher_shim.__file__).read_text(encoding="utf-8")
        self.assertIn(old, source, msg="the step to replace is in the shim")
        path = self.outside / "shim.py"
        path.write_text(source.replace(old, new), encoding="utf-8")
        return str(path)


class LauncherDeathTests(LauncherCase):
    """The launcher shim is gone before it has reported the end of the worker."""

    def test_a_launcher_killed_while_the_worker_runs_leaves_no_process_behind(self) -> None:
        """The loss is named, no exit status is claimed, the whole run is ended."""
        self.ledger.at_end = self.running
        outcome = self.execute(self.worker(), should_stop=self.kill_the_launcher)
        self.assertEqual(len(self.killed), 1, msg="the launcher was killed")
        self.assertEqual(self.running(), [], msg="the worker and its child are gone")
        self.assertIn("launcher", outcome.observation_lost or "", msg="the loss is named")
        self.assertIsNone(outcome.exit_status, msg="no status is claimed")
        self.assertEqual(len(outcome.survivors), 2, msg="both are named")
        self.assertEqual(outcome.unresolved, (), msg="and both were shown gone")
        self.assertEqual(self.ledger.left_at_end, [], msg="the end is written after the sweep")
        self.assertIn("launcher", self.notes(), msg="the loss is in the notes too")

    def test_a_launcher_gone_before_it_reported_a_worker_that_is_there(self) -> None:
        """The cleanup finds the run's processes, so the worker did start."""
        with mock.patch.object(
            launcher_shim, "__file__", self.shim_that(REPORTED, self.waiting_death())
        ):
            outcome = self.execute(self.worker())
        self.assertEqual(self.running(), [], msg="the worker and its child are gone")
        self.assertIn("launcher", outcome.observation_lost or "", msg="the loss is named")

    def test_a_launcher_gone_before_there_was_a_worker_is_a_launch_error(self) -> None:
        """Nothing of the run is found, so nothing was started."""
        with (
            mock.patch.object(launcher_shim, "__file__", self.shim_that(LAUNCHED, DIE)),
            self.assertRaisesRegex(LaunchError, "ended without reporting", msg="as before"),
        ):
            self.execute(self.worker())
        self.assertFalse(self.pids.exists(), msg="no worker ran")

    def test_a_worker_is_swept_when_its_identity_cannot_be_stored(self) -> None:
        """The loss is named, and the run's processes are ended."""
        self.started = RefusingIdentities(self.pids)
        outcome = self.execute(self.worker())
        self.assertIn("cannot be stored", outcome.observation_lost or "", msg="the loss")
        self.assertEqual(self.running(), [], msg="the worker and its child are gone")

    def test_a_sweep_that_could_not_look_does_not_say_that_nothing_was_started(self) -> None:
        """No STARTED and nobody found is no evidence while the looks are incomplete."""
        self.table = BlindTable()
        step = self.shim_that(REPORTED, self.waiting_death())
        with mock.patch.object(launcher_shim, "__file__", step):
            outcome = self.execute(self.worker())
        self.assertTrue(outcome.cleanup_uncertain, msg="the run is held back")
        self.assertIn("launcher", outcome.observation_lost or "", msg="and the loss is named")

    def test_an_uncertain_sweep_of_a_failed_run_is_noted(self) -> None:
        """Nobody is named, so the run is held back."""
        self.table = BlindTable()
        self.started = RefusingIdentities(self.pids)
        outcome = self.execute(self.worker())
        self.assertIn("cannot be stored", outcome.observation_lost or "", msg="the loss")
        self.assertTrue(outcome.cleanup_uncertain, msg="nothing was shown empty")

    def test_a_fault_while_ending_does_not_replace_the_first_error(self) -> None:
        """The first fault is the reason; the second is told after it."""
        self.started = RefusingIdentities(self.pids)
        stop = DiskWatch.stop

        def stop_then_fail(watch: DiskWatch) -> None:
            stop(watch)
            message = "the walk would not stop"
            raise OSError(message)

        with mock.patch.object(DiskWatch, "stop", stop_then_fail):
            outcome = self.execute(self.worker())
        self.assertIn("cannot be stored", outcome.faults[0], msg="the first fault first")
        self.assertIn("would not stop", " ".join(outcome.faults[1:]), msg="then the second")
        self.assertIn("would not stop", self.notes(), msg="the second fault is written")
        self.assertEqual(self.running(), [], msg="the worker and its child are gone")

    def test_a_fault_while_ending_does_not_hide_the_lost_launcher(self) -> None:
        """The run ends as a lost view; the fault is noted."""
        fault = RuntimeError("the output cannot be handed on")
        with mock.patch.object(OutputTail, "drain", side_effect=fault):
            outcome = self.execute(self.worker(), should_stop=self.kill_the_launcher)
        self.assertIn("launcher", outcome.observation_lost or "", msg="the loss is named")
        self.assertIn("cannot be handed on", self.notes(), msg="the fault is written")
        self.assertEqual(self.running(), [], msg="the worker and its child are gone")


if __name__ == "__main__":
    unittest.main()
