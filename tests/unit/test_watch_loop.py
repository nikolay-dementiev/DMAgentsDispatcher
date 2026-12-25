"""Tests of the watch loop: it wakes when the next look at the process table is due."""

# ruff: noqa: ARG002 - fakes must match the port signatures even where they ignore an argument

import os
import sys
import tempfile
import unittest
from pathlib import Path

from agents_dispatcher.adapters.system.os_disk_walk import OsDiskWalk
from agents_dispatcher.adapters.system.seatbelt_confinement import (
    ConfinementConfig,
    SeatbeltConfinement,
)
from agents_dispatcher.adapters.system.seatbelt_profile import CLAUDE_CODE
from agents_dispatcher.application.containment import RETRY_S
from agents_dispatcher.application.ports import (
    EgressEndpoint,
    ExecutionOutcome,
    PreparedWorkspace,
    ProcessSpec,
    WorkerCommand,
)
from agents_dispatcher.application.settings import ObservationSettings, WalkSettings
from agents_dispatcher.domain.process import Absence
from agents_dispatcher.domain.routing import TaskMode
from agents_dispatcher.domain.run import LimitKind, Limits, RunId
from tests.support.cleanup_observer import SpyCleanupObserver
from tests.support.clock import FakeClock
from tests.support.fake_world import FakeWorld
from tests.support.process_kit import NullLedger, SpyStarter

SCAN_S = 1.0
TURNS = 6


class QuietShim:
    """A shim that says nothing for some turns, then reports the worker's end."""

    pid = 100
    process_id = "shim"

    def __init__(self, clock: FakeClock) -> None:
        """Let every wait for a line pass on the clock."""
        self.stdout = self
        self.waits: list[float] = []
        self._clock = clock
        self._ended = False
        self.sleep_at: tuple[int, float] | None = None  # the turn the machine sleeps in, how long
        self.stall_s = 0.0  # awake time lost in that turn too

    def read_line(self, timeout_s: float) -> str | None:
        """Wait the whole timeout with nothing to say, until the last turn."""
        if self._ended:
            return ""
        self.waits.append(timeout_s)
        self._clock.advance(timeout_s)
        if self.sleep_at is not None and len(self.waits) == self.sleep_at[0]:
            self._clock.suspend(self.sleep_at[1])
            self._clock.advance(self.stall_s)
        if len(self.waits) < TURNS:
            return None
        self._ended = True
        return "EXIT 0\n"

    def send(self, text: str) -> None:
        """Accept the specification."""

    def wait(self, timeout_s: float) -> int:
        """End with success."""
        return 0

    def kill_group(self) -> None:
        """Kill nothing."""

    def close(self) -> None:
        """Close nothing."""


class ShimStarter(SpyStarter):
    """Hands out the quiet shim."""

    def __init__(self, shim: QuietShim) -> None:
        """Keep the shim."""
        super().__init__()
        self._shim = shim

    def start_piped(self, spec: ProcessSpec) -> QuietShim:
        """Return the shim."""
        return self._shim


class GoneTable:
    """A process table in which nothing is left to read."""

    def basics(self, pid: int) -> Absence:
        """Say the process is gone."""
        return Absence.GONE

    def group_members(self, pgid: int) -> list[int]:
        """Name nobody."""
        return []

    def footprint(self, pid: int) -> int | None:
        """Weigh nothing."""
        return None

    def environment(self, pid: int) -> dict[str, str] | None:
        """Show nothing."""
        return None


class NoSleeper:
    """Returns at once."""

    def sleep(self, seconds: float) -> None:
        """Wait for nothing."""


class WatchLoopTests(unittest.TestCase):
    """The loop around the observer."""

    def run_watch(
        self,
        world: FakeWorld,
        *,
        sleep_at: tuple[int, float] | None = None,
        sleep_in_look: tuple[int, float] | None = None,
        stall_s: float = 0.0,
    ) -> tuple[QuietShim, ExecutionOutcome]:
        """Run one confined worker whose shim stays quiet."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        (root / "tree").mkdir()
        (root / "logs").mkdir()
        (root / "logs" / "stdout.txt").touch()  # the shim would have opened it
        clock = FakeClock.slept()
        shim = QuietShim(clock)
        shim.sleep_at = sleep_at
        shim.stall_s = stall_s
        if sleep_in_look is not None:
            number, seconds = sleep_in_look
            world.after_look = lambda: clock.suspend(seconds) if world.looks == number else None
        confinement = SeatbeltConfinement(
            ConfinementConfig(
                denied_reads=(),
                term_grace_s=0.1,
                kill_wait_s=0.1,
                scan_s=SCAN_S,
                interpreter=sys.executable,
                provider=CLAUDE_CODE,
                observation=ObservationSettings(1.0, 2.0, 2.0, 5.0, 2, 8),
                file_bytes=1 << 30,
                descriptors=64,
                aggregate_descriptors=1000,
                output_bytes=1 << 30,
                sandbox_bytes=1 << 40,
                sandbox_inodes=1 << 30,
                walk=WalkSettings(interval_s=60.0, maximum_age_s=600.0),
            ),
            table=GoneTable(),
            clock=clock,
            awake=clock,
            census=world,
            signaller=world,
            sleeper=NoSleeper(),
            disk_walk=OsDiskWalk(),
            protected=lambda _marker: frozenset(),
            starter=ShimStarter(shim),
            ledger=NullLedger(),
            new_process_id=lambda: "worker",
            observer=SpyCleanupObserver(),
        )
        tree = os.fspath(root / "tree")
        run_id = RunId("3f2b8c1e-9d4a-4e6b-8a1c-2f5d7e9b0c11")
        outcome = confinement.run(
            WorkerCommand((sys.executable,), {}, "brief", os.fspath(root)),
            PreparedWorkspace("base", run_id, os.fspath(root), tree, "branch"),
            EgressEndpoint("127.0.0.1", 9),
            Limits(hard_s=600.0, memory_bytes=1 << 40),
            lambda _identity: None,
            lambda: False,
            TaskMode.READ,
        )
        return shim, outcome

    def test_a_retry_that_is_due_is_not_held_back_by_the_scan(self) -> None:
        """Two incomplete looks in a row, and a healthy run is still not lost."""
        world = FakeWorld()
        world.incomplete_on = {2, 3}
        shim, outcome = self.run_watch(world)
        self.assertIn(RETRY_S, [round(wait, 6) for wait in shim.waits], msg="woke for the retry")
        self.assertIsNone(outcome.observation_lost, msg="nothing lost")
        self.assertEqual(outcome.exit_status, 0, msg="the worker ended by itself")

    def test_the_first_wait_is_the_scan_interval(self) -> None:
        """No look is due yet, so the loop neither spins nor waits longer than one scan."""
        shim, _outcome = self.run_watch(FakeWorld())
        self.assertEqual(shim.waits[0], SCAN_S, msg="one scan")

    def test_a_run_survives_a_sleep_of_the_machine(self) -> None:
        """A sleep during a look, within the hard limit: nothing is lost and nothing is over."""
        _shim, outcome = self.run_watch(FakeWorld(), sleep_in_look=(2, 300.0))
        self.assertIsNone(outcome.observation_lost, msg="nothing lost")
        self.assertIsNone(outcome.limit_hit, msg="no limit")
        self.assertEqual(outcome.exit_status, 0, msg="the worker ended by itself")

    def test_a_run_that_slept_past_its_hard_limit_is_ended_as_overdue(self) -> None:
        """The hard limit counts the sleep, and it is judged before a view that is stale too."""
        _shim, outcome = self.run_watch(FakeWorld(), sleep_at=(2, 3600.0), stall_s=10.0)
        self.assertEqual(outcome.limit_hit, LimitKind.TIME, msg="overdue")
        self.assertIsNone(outcome.observation_lost, msg="not a lost view")


if __name__ == "__main__":
    unittest.main()
