"""The caller's own reference: what is accepted, where it is stored and how `list` finds it."""

import sqlite3
import unittest
import uuid
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from agents_dispatcher.application.errors import RunStoreError
from agents_dispatcher.application.ports import AcceptedRun
from agents_dispatcher.application.run_listing import RunListQuery
from agents_dispatcher.domain.run import Limits, RunId, TaskSpec, validate_caller_ref
from tests.support.routing import ROUTING
from tests.unit.test_run_lister import ListerCase

ACCEPTED_TEXTS = (
    "a",
    "A" * 128,
    "job-12",
    "queue/eu.1:batch#4@host+x=y_z",
)
REFUSED_TEXTS = (
    "",
    "abc\n",
    "\nabc",
    "a b",
    "a\x1b[31m",
    "a\x00",
    "A" * 129,
    "\u0437\u0432\u0456\u0442",
    "a%",
    "'",
)


class ValidationTests(unittest.TestCase):
    """The whole text must be made of the allowed characters."""

    def test_the_allowed_characters_and_lengths_are_accepted(self) -> None:
        """One to 128 characters of the fixed set."""
        for text in ACCEPTED_TEXTS:
            with self.subTest(text=text):
                self.assertEqual(validate_caller_ref(text), text, msg="kept as given")

    def test_anything_else_is_refused_without_being_repeated(self) -> None:
        """A final line feed, an escape sequence and an over-long text do not pass."""
        for text in REFUSED_TEXTS:
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as caught:
                    validate_caller_ref(text)
                message = str(caught.exception)
                self.assertIn("caller reference", message, msg="names what was refused")
                self.assertNotIn("\x1b", message, msg="nothing raw reaches a terminal")
                self.assertNotIn("A" * 129, message, msg="not repeated")

    def test_a_task_specification_refuses_a_bad_reference(self) -> None:
        """Both front ends build one, so both refuse it before anything starts."""
        with self.assertRaises(ValueError):
            TaskSpec(repo="/work", task="do", caller_ref="abc\n")
        self.assertIsNone(TaskSpec(repo="/work", task="do").caller_ref, msg="optional")


class StoreTests(ListerCase):
    """The reference is kept with the run and filters the list."""

    def accept_with(self, caller_ref: str | None) -> RunId:
        """Accept one run that carries `caller_ref`."""
        self.now += 1.0
        run_id = RunId(str(uuid.uuid4()))
        accepted = AcceptedRun(run_id, "/work/example", "a task", Limits(60.0, 1024), ROUTING)
        self.store().accept(replace(accepted, caller_ref=caller_ref))
        return run_id

    def make_version_6(self) -> None:
        """Turn the store into what the previous version wrote."""
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("ALTER TABLE runs DROP COLUMN caller_ref")
            connection.execute("UPDATE schema_meta SET version = 6")

    def test_the_reference_is_read_back_and_listed(self) -> None:
        """What was given comes back; a run without one has none."""
        named, unnamed = self.accept_with("job-1"), self.accept_with(None)
        for run_id, expected in ((named, "job-1"), (unnamed, None)):
            found = self.store().find(run_id)
            self.assertIsNotNone(found, msg="stored")
            self.assertEqual(found and found.caller_ref, expected, msg="as given")
        listed = self.lister().recent(RunListQuery(limit=10))
        self.assertEqual([run.caller_ref for run in listed], [None, "job-1"], msg="newest first")

    def test_the_filter_matches_exactly(self) -> None:
        """A prefix, another case and a run without a reference do not match."""
        wanted = self.accept_with("job-1")
        for other in ("job-10", "JOB-1", "job", None):
            self.accept_with(other)
        self.assertEqual(
            self.ids(RunListQuery(limit=10, caller_ref="job-1")), [wanted.value], msg="only it"
        )

    def test_a_version_6_store_is_listed_before_it_is_migrated(self) -> None:
        """`list` only reads, so it takes the missing column as no reference."""
        run_id = self.accept_with("job-1")
        self.make_version_6()
        listed = self.lister().recent(RunListQuery(limit=10))
        self.assertEqual([(run.run_id, run.caller_ref) for run in listed], [(run_id, None)])
        self.assertEqual(
            self.ids(RunListQuery(limit=10, caller_ref="job-1")), [], msg="none has it"
        )

    def test_a_file_without_the_runs_table_is_an_error_with_the_filter_too(self) -> None:
        """An unreadable store is not the same as a store with no such run."""
        Path(self.path).parent.mkdir(parents=True)
        Path(self.path).touch()
        for query in (RunListQuery(limit=2), RunListQuery(limit=2, caller_ref="job-1")):
            with self.subTest(caller_ref=query.caller_ref), self.assertRaises(RunStoreError):
                self.lister().recent(query)

    def test_a_version_6_store_is_migrated_and_keeps_its_runs(self) -> None:
        """The first write adds the column and raises the version."""
        old = self.accept_with("job-1")
        self.make_version_6()
        new = self.accept_with("job-2")
        self.assertEqual(self.ids(RunListQuery(limit=10)), [new.value, old.value], msg="both")
        with closing(sqlite3.connect(self.path)) as connection:
            version = connection.execute("SELECT version FROM schema_meta").fetchone()
        self.assertEqual(version, (7,), msg="migrated")


if __name__ == "__main__":
    unittest.main()
