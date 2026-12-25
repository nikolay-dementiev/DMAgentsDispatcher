"""Tests of the run-time observer: the descendant ledger and the memory of the tracked tree."""

import unittest

from agents_dispatcher.application.containment import RETRY_S, RunObserver
from agents_dispatcher.application.settings import ObservationSettings
from agents_dispatcher.domain.attribution import RunFacts
from agents_dispatcher.domain.process import ProcessKey
from tests.support.clock import FakeClock
from tests.support.fake_world import FakeProcess, FakeWorld

MARKER = "run-1"
SHIM = ProcessKey(100, 1000.0)
LATER = 1001.0
MIB = 1_048_576  # the weight of every live process in the fake world
SETTINGS = ObservationSettings(1.0, 2.0, 2.0, 5.0, 2, 8)


def facts() -> RunFacts:
    """Build the facts of run-1: shim 100 leads group 100."""
    return RunFacts(
        marker=MARKER,
        shim=SHIM,
        group=100,
        roots=("/state/runs/run-1",),
        remembered=frozenset(),
        protected_pids=frozenset({0, 1}),
        protected_keys=frozenset(),
        path_until=None,
    )


def child_of_shim(pid: int) -> FakeProcess:
    """Build a process whose parent is the shim and which sits in another group."""
    return FakeProcess(key=ProcessKey(pid, LATER), ppid=SHIM.pid, pgid=pid)


class ObserverTests(unittest.TestCase):
    """What the watch sees between two scans."""

    def setUp(self) -> None:
        """Create a world, a clock and an observer over them."""
        super().setUp()
        self.world = FakeWorld()
        self.clock = FakeClock()
        self.observer = RunObserver(self.world, self.clock, SETTINGS, facts())

    def test_the_first_call_looks_at_once_and_sums_the_tracked_tree(self) -> None:
        """Two descendants of the shim weigh two units; nothing waits for an interval."""
        self.world.add(child_of_shim(200))
        self.world.add(child_of_shim(201))
        self.assertEqual(self.observer.memory(), 2 * MIB, "memory of the tree")

    def test_the_look_carries_the_start_time_of_the_shim(self) -> None:
        """A process older than the shim cannot have inherited the marker."""
        self.observer.memory()
        self.assertEqual(self.world.marker_sinces, [SHIM.start_time], "told what the shim's age is")

    def test_no_new_look_is_taken_before_the_interval_has_passed(self) -> None:
        """The table is read at most once per process interval."""
        self.world.add(child_of_shim(200))
        self.observer.memory()
        self.clock.advance(0.5)
        self.observer.memory()
        self.assertEqual(self.world.looks, 1, "still the first look")
        self.clock.advance(0.6)
        self.observer.memory()
        self.assertEqual(self.world.looks, 2, "a second look after the interval")

    def test_paths_are_read_only_at_the_path_interval(self) -> None:
        """The dear read of working directories and open files runs on its own, slower clock."""
        self.observer.memory()
        for _ in range(3):
            self.clock.advance(1.0)
            self.observer.memory()
        self.assertEqual(self.world.looks, 4, "four looks in three seconds")
        self.assertEqual(self.world.path_looks, 2, "paths at 0 s and at 2 s only")

    def test_a_descendant_that_hides_afterwards_still_counts(self) -> None:
        """Remembered by pid and start time, it counts after its parent and marker are gone."""
        hidden = self.world.add(child_of_shim(200))
        self.observer.memory()
        hidden.ppid = 1
        hidden.pgid = 200
        self.clock.advance(1.5)
        self.assertEqual(self.observer.memory(), MIB, "the hidden process is still weighed")
        self.assertIn(hidden.key, self.observer.remembered, "and remembered")

    def test_descriptors_are_summed_over_the_tracked_tree_hidden_ones_included(self) -> None:
        """Together the processes hold more than any one of them: the sum is what is watched."""
        self.world.add(child_of_shim(200)).descriptors = 40
        hidden = self.world.add(child_of_shim(201))
        hidden.descriptors = 70
        self.observer.memory()
        hidden.ppid = 1
        hidden.pgid = 201
        self.clock.advance(1.5)
        self.observer.memory()
        self.assertEqual(self.observer.descriptors(), 110, "forty and seventy, the hidden one too")

    def test_a_process_that_ended_no_longer_counts(self) -> None:
        """A remembered key is weighed only while that process is alive."""
        gone = self.world.add(child_of_shim(200))
        self.observer.memory()
        gone.alive = False
        self.clock.advance(1.5)
        self.assertEqual(self.observer.memory(), 0, "nothing left to weigh")

    def test_a_process_look_that_stays_incomplete_past_its_maximum_age_is_a_loss(self) -> None:
        """Two seconds is the maximum age of the process look in these settings."""
        self.observer.memory()
        self.world.incomplete_from = 2
        self.clock.advance(1.5)
        self.observer.memory()
        self.assertIsNone(self.observer.lost(), "one incomplete look is not yet a loss")
        self.clock.advance(1.0)
        self.observer.memory()
        lost = self.observer.lost()
        self.assertIn("process", lost or "", "the process look is named")

    def test_a_path_look_older_than_its_maximum_age_is_a_loss_though_the_process_look_is_fresh(
        self,
    ) -> None:
        """Five seconds is the maximum age of the path look; the cheap look keeps succeeding."""
        self.observer.memory()
        self.world.paths_incomplete_from = 2
        for _ in range(6):
            self.clock.advance(1.0)
            self.observer.memory()
        lost = self.observer.lost()
        self.assertIn("path", lost or "", "the path look is named")

    def test_the_watch_asks_for_newer_processes_only(self) -> None:
        """Older ones cannot belong to the run by what such a read would show."""
        self.observer.memory()
        self.assertEqual(self.world.newer_onlys, [True], msg="asked so")

    def test_an_incomplete_look_is_tried_again_soon_with_the_paths_it_owed(self) -> None:
        """Not a whole interval later."""
        self.world.incomplete_on = {1}
        self.observer.memory()
        self.clock.advance(RETRY_S)
        self.observer.memory()
        self.assertEqual((self.world.looks, self.world.path_looks), (2, 2), msg="again, with paths")
        self.clock.advance(RETRY_S)
        self.observer.memory()
        self.assertEqual(self.world.looks, 2, msg="a complete look waits for its interval")

    def test_the_pause_before_a_retry_counts_from_the_end_of_the_look(self) -> None:
        """A slow look is not followed by another at once."""
        self.world.incomplete_on = {1}
        self.world.after_look = lambda: self.clock.advance(0.5)
        self.observer.memory()
        self.observer.memory()
        self.assertEqual(self.world.looks, 1, msg="not at once")
        self.assertAlmostEqual(self.observer.next_look_in(), RETRY_S, msg="from the end")

    def test_the_descriptors_are_those_of_the_look_memory_took(self) -> None:
        """One look for each turn of the watch."""
        self.observer.memory()
        self.clock.advance(5.0)
        self.observer.descriptors()
        self.assertEqual(self.world.looks, 1, msg="no second look")

    def test_a_path_loss_speaks_of_the_last_look_that_read_paths(self) -> None:
        """Not of a cheaper look that was taken since."""
        self.world.paths_incomplete_from = 1
        self.world.unread = 4
        self.observer.memory()
        for _ in range(5):
            self.clock.advance(1.0)
            self.observer.memory()
        self.assertEqual(self.world.path_looks, 4, msg="the last look was a cheap one")
        self.clock.advance(0.6)
        lost = self.observer.lost() or ""
        self.assertIn("path", lost, msg="the path look is named")
        self.assertIn("could not read 4 processes", lost, msg="and what it could not read")

    def test_a_complete_look_counts_its_interval_from_its_start(self) -> None:
        """A slow one does not push the next one further out."""
        self.world.after_look = lambda: self.clock.advance(0.6)
        self.observer.memory()
        self.assertAlmostEqual(self.observer.next_look_in(), 0.4, msg="one interval from the start")

    def test_a_loss_says_how_many_processes_could_not_be_read(self) -> None:
        """So that a refused read is not mistaken for a slow machine."""
        self.observer.memory()
        self.world.incomplete_from = 2
        self.world.unread = 3
        self.clock.advance(2.5)
        self.observer.memory()
        self.assertIn("could not read 3 processes", self.observer.lost() or "", msg="counted")

    def test_a_loss_after_an_unlisted_table_says_so(self) -> None:
        """No process was counted because there was no list."""
        self.observer.memory()
        self.world.incomplete_from = 2
        self.clock.advance(2.5)
        self.observer.memory()
        self.assertIn("could not be listed", self.observer.lost() or "", msg="named")

    def test_a_loss_after_slow_looks_says_how_long_the_look_took(self) -> None:
        """The look was complete but the age ran out."""
        self.world.after_look = lambda: self.clock.advance(2.5)
        self.observer.memory()
        self.assertIn("the last look took 2.5 s", self.observer.lost() or "", msg="duration")

    def test_complete_looks_are_never_a_loss(self) -> None:
        """A long run that keeps being looked at loses nothing."""
        for _ in range(20):
            self.clock.advance(1.0)
            self.observer.memory()
        self.assertIsNone(self.observer.lost(), "nothing lost")


class SleepTests(unittest.TestCase):
    """A sleep of the machine ages no look; a stall of the awake machine still does."""

    def setUp(self) -> None:
        """Create a world, a clock and an observer that has looked once."""
        super().setUp()
        self.world = FakeWorld()
        self.clock = FakeClock()
        self.observer = RunObserver(self.world, self.clock, SETTINGS, facts())
        self.observer.memory()

    def test_a_sleep_between_two_looks_is_no_loss(self) -> None:
        """Neither before the next look nor after it."""
        self.clock.suspend(3600.0)
        self.assertIsNone(self.observer.lost(), "the last look is as fresh as before the sleep")
        self.observer.memory()
        self.assertIsNone(self.observer.lost(), "and after the next one")

    def test_a_sleep_during_a_look_is_no_loss(self) -> None:
        """The look that was slept through is not a slow one."""
        self.world.after_look = lambda: self.clock.suspend(3600.0)
        self.clock.advance(1.0)
        self.observer.memory()
        self.assertIsNone(self.observer.lost(), "nothing lost by sleeping")

    def test_the_time_until_the_next_look_does_not_shrink_in_a_sleep(self) -> None:
        """The interval is one of awake time."""
        self.clock.advance(0.4)
        self.clock.suspend(3600.0)
        self.assertAlmostEqual(self.observer.next_look_in(), 0.6, msg="still to wait")

    def test_a_stall_of_the_awake_machine_is_still_a_loss(self) -> None:
        """Time that passed awake counts, also after a sleep."""
        self.clock.suspend(3600.0)
        self.clock.advance(SETTINGS.process_max_age_s + 0.1)
        self.assertIsNotNone(self.observer.lost(), "too old")


if __name__ == "__main__":
    unittest.main()
