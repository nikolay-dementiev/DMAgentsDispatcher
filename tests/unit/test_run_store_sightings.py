"""The times the account was seen, and why a run folder was kept, on real store files."""

import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from agents_dispatcher.adapters.system.sqlite_run_lister import SqliteRunLister
from agents_dispatcher.adapters.system.sqlite_run_store import SqliteRunStore
from agents_dispatcher.adapters.system.sqlite_sightings import AccountClock
from agents_dispatcher.application.errors import RunStoreError
from agents_dispatcher.application.ports import AcceptedRun, FinishRecord, ProcessIdentity
from agents_dispatcher.application.run_listing import RunListQuery
from agents_dispatcher.domain.retention import FileState, KeptReason, Sighting
from agents_dispatcher.domain.routing import RunRouting, TaskMode
from agents_dispatcher.domain.run import Limits, RunId, RunState, Survivor, TerminalReason

HOUR = 3600.0
RUN = RunId("3f2b8c1e-5d4a-4b7e-9c3a-1f2e3d4c5b6a")
RECORD = FinishRecord(TerminalReason.FAILED, None, 0, None, None, 1.0, "{}")


def accepted(run_id: RunId = RUN) -> AcceptedRun:
    """Return a run as `start` records it."""
    routing = RunRouting("implement", TaskMode.WRITE, "anthropic", None, None, ())
    return AcceptedRun(run_id, "/work/repo", "task", Limits(60.0, 1024), routing)


class Clock:
    """One boot whose wall and continuous clocks a test moves."""

    def __init__(self) -> None:
        """Start at an arbitrary time."""
        self.wall = 1_000_000.0
        self.continuous = 500.0

    def pass_by(self, seconds: float) -> None:
        """Let both clocks advance."""
        self.wall += seconds
        self.continuous += seconds

    def read(self) -> Sighting:
        """Return the sighting of now."""
        return Sighting(self.wall, "boot", self.continuous)


class StoreCase(unittest.TestCase):
    """A temporary store with a clock the test moves."""

    def setUp(self) -> None:
        """Make the directory and the clock."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = str(Path(directory.name) / "state" / "runs.sqlite3")
        self.clock = Clock()
        self.store = SqliteRunStore(
            self.path,
            epoch_s=lambda: self.clock.wall,
            busy_s=2.0,
            account_clock=AccountClock(self.clock.read, HOUR),
        )

    def walls(self) -> list[float]:
        """Return the wall times of the rows, in the order written."""
        return [sighting.wall_s for sighting in self.store.sightings()]


class SightingTests(StoreCase):
    """Writing and reading the rows."""

    def test_at_most_one_row_in_an_interval_and_one_for_any_step_back(self) -> None:
        """In the order written, not in the order of the wall clock."""
        start = self.clock.wall
        self.store.note_seen()
        self.clock.pass_by(60)
        self.store.note_seen()
        self.clock.pass_by(HOUR)
        self.store.note_seen()
        self.clock.wall -= 2 * HOUR
        self.store.note_seen()
        self.assertEqual(
            self.walls(), [start, start + 60 + HOUR, start + 60 - HOUR], msg="three rows"
        )
        self.assertEqual(self.store.sightings()[0], Sighting(start, "boot", 500.0), msg="kept")

    def test_the_end_of_a_run_writes_a_row_not_later_than_the_end(self) -> None:
        """A week after the last row, the row of the end is what the age counts from."""
        self.store.accept(accepted())
        self.store.note_seen()
        self.clock.pass_by(7 * 24 * HOUR)
        self.store.finish(RUN, RECORD)
        self.assertEqual(self.walls()[-1], self.store.get(RUN).finished_at, msg="a row at the end")

    def test_an_end_inside_the_interval_writes_its_own_row(self) -> None:
        """Else the time before the end would count as the age of what ended."""
        self.store.accept(accepted())
        self.store.note_seen()
        self.clock.pass_by(HOUR - 1)
        self.store.finish(RUN, RECORD)
        self.assertEqual(self.walls()[-1], self.store.get(RUN).finished_at, msg="a row at the end")

    def test_the_row_of_an_end_is_never_later_than_the_end(self) -> None:
        """The clock is read a moment after the end was stamped."""
        store = SqliteRunStore(
            self.path,
            epoch_s=lambda: self.clock.wall - 10,
            busy_s=2.0,
            account_clock=AccountClock(self.clock.read, HOUR),
        )
        store.accept(accepted())
        store.finish(RUN, RECORD)
        self.assertEqual(self.walls(), [self.clock.wall - 10], msg="clamped to the end")

    def test_a_run_closed_by_another_program_writes_a_row(self) -> None:
        """A run nobody took over."""
        self.store.accept(accepted())
        self.assertTrue(self.store.finish_unclaimed(RUN, RECORD), msg="closed")
        self.assertEqual(self.walls(), [self.clock.wall], msg="a row")

    def test_an_end_that_is_refused_writes_nothing(self) -> None:
        """The row and the end are one write."""
        with self.assertRaises(RunStoreError):
            self.store.finish(RUN, RECORD)
        self.assertEqual(self.walls(), [], msg="rolled back")

    def test_showing_a_released_run_gone_writes_a_row(self) -> None:
        """The age of a released run counts from that row."""
        would_be = FinishRecord(TerminalReason.FAILED, None, 0, None, 1, 1.0, "failed")
        self.store.accept(accepted())
        self.store.claim(RUN, ProcessIdentity(pgid=4321, start_time_s=55.5))
        self.store.set_state(RUN, RunState.FINALIZING)
        self.store.quarantine(
            RUN, would_be, (Survivor(pid=901, start_time=1234.5, sources=("group",)),)
        )
        self.store.release(RUN, would_be, note="by hand", released_at=self.clock.wall)
        before = len(self.walls())
        self.clock.wall += 5
        self.store.mark_verified(RUN, verified_at=self.clock.wall)
        self.assertEqual(self.walls()[before:], [self.clock.wall], msg="one row, within the hour")

    def test_a_store_without_an_account_clock_cannot_note(self) -> None:
        """A silent skip would leave ages to be counted from older rows."""
        store = SqliteRunStore(self.path, epoch_s=lambda: 1.0, busy_s=2.0)
        with self.assertRaises(RunStoreError):
            store.note_seen()


class LogSeenTests(StoreCase):
    """When each log file was first seen in the state it has."""

    def test_the_first_sighting_stays_while_the_file_does_not_change(self) -> None:
        """Later rows do not move it."""
        state = FileState("agentsd-2026-01-01.log", 7, 10, 1)
        self.store.note_seen()
        first = self.store.note_logs([state])
        self.assertEqual(first, {state.path: self.store.sightings()[0].number}, msg="the newest")
        self.clock.pass_by(2 * HOUR)
        self.store.note_seen()
        self.assertEqual(self.store.note_logs([state]), first, msg="unchanged")

    def test_any_change_of_the_file_makes_it_first_seen_now(self) -> None:
        """Appended to, replaced under the same name, or given another time."""
        state = FileState("agentsd-2026-01-01.log", 7, 10, 1)
        changes = (replace(state, inode=8), replace(state, size=11), replace(state, mtime_ns=2))
        for changed in changes:
            with self.subTest(changed=changed):
                self.store.note_logs([state])
                self.clock.pass_by(2 * HOUR)
                self.store.note_seen()
                newest = self.store.sightings()[-1].number
                noted = self.store.note_logs([changed])
                self.assertEqual(noted, {state.path: newest}, msg="now")

    def test_a_removed_file_whose_name_comes_back_is_new(self) -> None:
        """Its row went with it."""
        state = FileState("agentsd-2026-01-01.log", 7, 10, 1)
        self.store.note_seen()
        first = self.store.note_logs([state])
        self.store.note_logs([])
        self.clock.pass_by(2 * HOUR)
        self.store.note_seen()
        self.assertGreater(self.store.note_logs([state])[state.path], first[state.path], msg="new")


class KeptReasonTests(StoreCase):
    """Why the folder was kept, written with the end of the run."""

    def test_the_reason_is_read_back(self) -> None:
        """And a run that kept nothing has none."""
        cases = {
            RUN: None,
            RunId("9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"): KeptReason.OUTPUT_UNREAD,
        }
        for run_id, reason in cases.items():
            with self.subTest(reason=reason):
                self.store.accept(accepted(run_id))
                self.store.finish(run_id, replace(RECORD, kept_reason=reason))
                self.assertEqual(self.store.get(run_id).kept_reason, reason, msg="kept")


class ListingTests(StoreCase):
    """`list` reads without migrating."""

    def test_a_version_seven_store_is_listed_before_it_is_migrated(self) -> None:
        """The missing column reads as no reason."""
        self.store.accept(accepted())
        connection = sqlite3.connect(self.path, isolation_level=None)
        connection.execute("ALTER TABLE runs DROP COLUMN kept_reason")
        connection.close()
        listed = SqliteRunLister(self.path, busy_s=2.0).recent(RunListQuery(limit=10))
        self.assertEqual([run.run_id for run in listed], [RUN], msg="listed")


class VersionTests(StoreCase):
    """A store of the previous version."""

    def test_a_version_seven_store_gains_the_columns_and_the_table(self) -> None:
        """No row is rewritten; old runs have no reason and there is no sighting."""
        self.store.accept(accepted())
        connection = sqlite3.connect(self.path, isolation_level=None)
        for statement in (
            "ALTER TABLE runs DROP COLUMN kept_reason",
            "ALTER TABLE runs DROP COLUMN text_removed_at",
            "DROP TABLE account_seen",
            "DROP TABLE log_seen",
            "UPDATE schema_meta SET version = 7",
        ):
            connection.execute(statement)
        connection.close()
        store = SqliteRunStore(self.path, epoch_s=lambda: 1.0, busy_s=2.0)
        self.assertIsNone(store.get(RUN).kept_reason, msg="no reason")
        self.assertEqual(store.sightings(), [], msg="no sighting")
        self.assertEqual(store.note_logs([]), {}, msg="the table of log files is there")


if __name__ == "__main__":
    unittest.main()
