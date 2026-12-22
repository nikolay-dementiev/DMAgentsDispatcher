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
from agents_dispatcher.adapters.system.seatbelt_confinement import SeatbeltConfinement
from agents_dispatcher.adapters.system.seatbelt_profile import CLAUDE_CODE, ProviderProfile
from agents_dispatcher.application.errors import LaunchError
from agents_dispatcher.application.ports import ProcessIdentity, ProcessSpec
from agents_dispatcher.domain.process import ProcessBasics
from tests.process.test_seatbelt_confinement import KILL_WAIT_S, TERM_GRACE_S, ConfinementCase
from tests.support.confinement_kit import real_confinement
from tests.support.process_kit import NullLedger

REPORTED = '    _report(f"STARTED {worker.pid}")\n'
LAUNCHED = "worker = _launch(spec)\n"
DIE = "os.kill(os.getpid(), signal.SIGKILL)\n"


class StartSeen(NullLedger):
    """Remembers that the supervisor has read the worker's start."""

    seen = False

    def started(
        self, spec: ProcessSpec, process_id: str, pid: int, start_time_s: float | None
    ) -> None:
        """Note that `STARTED` was read."""
        del spec, process_id, pid, start_time_s
        self.seen = True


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
        killed: list[int] = []

        def kill_the_launcher() -> bool:
            if not killed and self.ledger.seen and self.pids.exists():
                killed.append(self.started[0].pgid)
                os.kill(killed[0], signal.SIGKILL)
            return False

        outcome = self.execute(self.worker(), should_stop=kill_the_launcher)
        self.assertEqual(len(killed), 1, msg="the launcher was killed")
        self.assertEqual(self.running(), [], msg="the worker and its child are gone")
        self.assertIn("launcher", outcome.observation_lost or "", msg="the loss is named")
        self.assertIsNone(outcome.exit_status, msg="no status is claimed")
        self.assertEqual(len(outcome.survivors), 2, msg="both are named")
        self.assertEqual(outcome.unresolved, (), msg="and both were shown gone")

    def test_a_launcher_gone_before_it_reported_a_worker_that_is_there(self) -> None:
        """The cleanup finds the run's processes, so the worker did start."""
        waits = (
            f"    for _ in range(6000):\n        if os.path.exists({str(self.pids)!r}):\n"
            f"            break\n        time.sleep(0.01)\n    {DIE}"
        )
        with mock.patch.object(launcher_shim, "__file__", self.shim_that(REPORTED, waits)):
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
        """The first error reaches the caller, and the run's processes are ended."""
        self.started = RefusingIdentities(self.pids)
        with self.assertRaisesRegex(RuntimeError, "cannot be stored", msg="the first error"):
            self.execute(self.worker())
        self.assertEqual(self.running(), [], msg="the worker and its child are gone")


if __name__ == "__main__":
    unittest.main()
