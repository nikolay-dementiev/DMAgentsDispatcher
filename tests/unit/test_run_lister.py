"""Listing stored runs: newest first, filtered, bounded, and without ever touching the store."""

import os
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from agents_dispatcher.adapters.system.sqlite_run_lister import SqliteRunLister, open_read_only
from agents_dispatcher.adapters.system.sqlite_run_store import SqliteRunStore
from agents_dispatcher.application.errors import RunStoreError
from agents_dispatcher.application.ports import AcceptedRun, FinishRecord
from agents_dispatcher.application.run_listing import RunListQuery
from agents_dispatcher.domain.routing import TaskMode
from agents_dispatcher.domain.run import Limits, RunId, RunState, TerminalReason
from tests.support.routing import ROUTING

BUSY_S = 5.0
ENDED = FinishRecord(
    terminal_reason=TerminalReason.COMPLETED,
    branch=None,
    commits_on_branch=0,
    limit_hit=None,
    worker_exit_status=0,
    duration_s=1.0,
    report_json="{}",
)


class ListerCase(unittest.TestCase):
    """A temporary store with a clock the test moves."""

    def setUp(self) -> None:
        """Make an empty state folder path and a clock at a known time."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = str(Path(scratch.name) / "state" / "runs.sqlite3")
        self.now = 1_700_000_000.0

    def store(self) -> SqliteRunStore:
        """Open the store for writing, as a command that starts runs does."""
        return SqliteRunStore(self.path, epoch_s=lambda: self.now, busy_s=BUSY_S)

    def accept(
        self,
        store: SqliteRunStore,
        *,
        task: str = "a task",
        provider: str = "anthropic",
        task_type: str | None = "implement",
        mode: TaskMode = TaskMode.WRITE,
    ) -> RunId:
        """Accept one run one second after the previous one and return its id."""
        self.now += 1.0
        run_id = RunId(str(uuid.uuid4()))
        routing = replace(ROUTING, provider=provider, task_type=task_type, mode=mode)
        store.accept(AcceptedRun(run_id, "/work/example", task, Limits(60.0, 1024), routing))
        return run_id

    def lister(self) -> SqliteRunLister:
        """Return the read-only reader of the same file."""
        return SqliteRunLister(self.path, busy_s=BUSY_S)

    def ids(self, query: RunListQuery) -> list[str]:
        """Return the run ids the lister answers with."""
        return [run.run_id.value for run in self.lister().recent(query)]


class RecentTests(ListerCase):
    """What comes back and in what order."""

    def test_runs_come_newest_first_with_their_times_and_routing(self) -> None:
        """The last accepted run is first; a finished run carries its end time."""
        store = self.store()
        first = self.accept(store, task="one")
        second = self.accept(store, task="two", provider="openai", task_type="review")
        self.now += 5.0
        store.finish(first, ENDED)
        listed = self.lister().recent(RunListQuery(limit=10))
        self.assertEqual(
            [run.run_id for run in listed], [second, first], msg="newest accepted first"
        )
        self.assertEqual(
            (listed[0].task, listed[0].provider, listed[0].task_type, listed[0].state),
            ("two", "openai", "review", RunState.ACCEPTED),
            msg="the newest run's own facts",
        )
        self.assertEqual(listed[0].finished_at, None, msg="an unfinished run has no end time")
        self.assertEqual(listed[1].finished_at, self.now, msg="the end time of the finished run")
        self.assertEqual(listed[1].reason, TerminalReason.COMPLETED, msg="why it ended")
        self.assertLess(listed[1].accepted_at, listed[0].accepted_at, msg="accept times differ")

    def test_equal_accept_times_are_ordered_by_run_id_descending(self) -> None:
        """A tie is broken the same way every time."""
        store = self.store()
        ids = []
        for _ in range(4):
            self.now -= 1.0  # every run is accepted at the same second
            ids.append(self.accept(store).value)
        self.assertEqual(
            self.ids(RunListQuery(limit=10)), sorted(ids, reverse=True), msg="id breaks the tie"
        )

    def test_limit_bounds_the_answer(self) -> None:
        """Only the newest `limit` runs are returned."""
        store = self.store()
        made = [self.accept(store).value for _ in range(5)]
        self.assertEqual(self.ids(RunListQuery(limit=2)), made[::-1][:2], msg="the two newest")

    def test_a_read_run_shows_no_planned_branch_and_a_write_run_shows_its_branch(self) -> None:
        """The branch is the one `status` shows."""
        store = self.store()
        reading = self.accept(store, mode=TaskMode.READ)
        writing = self.accept(store)
        shown = {run.run_id: run.branch for run in self.lister().recent(RunListQuery(limit=5))}
        self.assertIsNone(shown[reading], msg="a read run has no branch")
        self.assertEqual(shown[writing], writing.branch_name, msg="a write run names its branch")


class FilterTests(ListerCase):
    """The filters narrow the answer and combine with AND."""

    def setUp(self) -> None:
        """Store four runs that differ in provider, task type and state."""
        super().setUp()
        store = self.store()
        self.a = self.accept(store, provider="anthropic", task_type="implement")
        self.b = self.accept(store, provider="openai", task_type="implement")
        self.c = self.accept(store, provider="openai", task_type="review")
        self.d = self.accept(store, provider="anthropic", task_type="review")
        store.finish(self.b, ENDED)

    def test_provider_filter(self) -> None:
        """Only that provider's runs."""
        self.assertEqual(
            self.ids(RunListQuery(limit=9, provider="openai")),
            [self.c.value, self.b.value],
            msg="openai runs",
        )

    def test_task_type_filter(self) -> None:
        """Only that task type's runs."""
        self.assertEqual(
            self.ids(RunListQuery(limit=9, task_type="review")),
            [self.d.value, self.c.value],
            msg="review runs",
        )

    def test_state_filter(self) -> None:
        """Only runs in that state."""
        self.assertEqual(
            self.ids(RunListQuery(limit=9, state=RunState.TERMINAL)),
            [self.b.value],
            msg="the finished run",
        )

    def test_filters_combine_with_and(self) -> None:
        """Provider and task type both have to match."""
        query = RunListQuery(limit=9, provider="openai", task_type="review")
        self.assertEqual(self.ids(query), [self.c.value], msg="openai and review")

    def test_a_filter_with_no_match_is_an_empty_answer(self) -> None:
        """No run is not an error."""
        self.assertEqual(self.ids(RunListQuery(limit=9, provider="nobody")), [], msg="empty")

    def test_a_filter_value_is_never_read_as_sql(self) -> None:
        """A quote in a value is data."""
        self.assertEqual(
            self.ids(RunListQuery(limit=9, provider="x' OR '1'='1")), [], msg="no injection"
        )


class ReadOnlyTests(ListerCase):
    """Reading changes and creates nothing."""

    def test_no_store_file_is_an_empty_answer_and_creates_nothing(self) -> None:
        """A fresh account has no state folder; listing must not make one."""
        self.assertEqual(self.lister().recent(RunListQuery(limit=5)), (), msg="no runs")
        self.assertFalse(Path(self.path).parent.exists(), msg="no folder was created")

    def test_reading_leaves_the_store_file_and_its_folder_exactly_as_they_were(self) -> None:
        """Same bytes, same modification time, no side file."""
        store = self.store()
        self.accept(store)
        file = Path(self.path)
        before = (
            file.read_bytes(),
            file.stat().st_mtime_ns,
            sorted(item.name for item in file.parent.iterdir()),
        )
        self.lister().recent(RunListQuery(limit=5))
        after = (
            file.read_bytes(),
            file.stat().st_mtime_ns,
            sorted(item.name for item in file.parent.iterdir()),
        )
        self.assertEqual(after, before, msg="a read wrote nothing")

    def test_the_connection_it_reads_with_refuses_every_write(self) -> None:
        """Not a promise of the code around it: the connection itself cannot write."""
        self.accept(self.store())
        with (
            closing(open_read_only(self.path, BUSY_S)) as connection,
            self.assertRaises(sqlite3.OperationalError, msg="a write is refused"),
        ):
            connection.execute("CREATE TABLE intruder (x)")

    def test_a_row_the_code_cannot_read_is_a_store_error_naming_the_path(self) -> None:
        """A state name from a newer or damaged store is reported, not a bare KeyError."""
        self.accept(self.store())
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("UPDATE runs SET state = 'NOT_A_STATE'")
            connection.commit()
        with self.assertRaises(RunStoreError, msg="reported as a store error") as caught:
            self.lister().recent(RunListQuery(limit=5))
        self.assertIn(self.path, str(caught.exception), msg="the path is named")

    def test_a_state_folder_that_cannot_be_searched_is_a_store_error(self) -> None:
        """A permission problem is told as one, not as an unexpected error."""
        self.accept(self.store())
        folder = Path(self.path).parent
        folder.chmod(0o000)
        self.addCleanup(folder.chmod, 0o700)
        if os.access(self.path, os.R_OK):
            self.skipTest("this account can read through a folder without permission")
        with self.assertRaises(RunStoreError, msg="reported as a store error") as caught:
            self.lister().recent(RunListQuery(limit=5))
        self.assertIn(self.path, str(caught.exception), msg="the path is named")

    def test_a_file_that_is_not_a_store_is_a_store_error_naming_the_path(self) -> None:
        """Garbage is reported, not hidden as an empty list."""
        Path(self.path).parent.mkdir(parents=True)
        Path(self.path).write_text("not a database", encoding="utf-8")
        with self.assertRaises(RunStoreError, msg="reported") as caught:
            self.lister().recent(RunListQuery(limit=5))
        self.assertIn(self.path, str(caught.exception), msg="the path is named")


if __name__ == "__main__":
    unittest.main()
