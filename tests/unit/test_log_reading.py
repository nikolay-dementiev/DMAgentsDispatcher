"""Tests of the use case that reads the work log: bounds, the window, and the unknown run."""

import unittest
from collections.abc import Callable

from agents_dispatcher.application.errors import UnknownRunError
from agents_dispatcher.application.log_read import (
    LogAnswer,
    LogQuery,
    LogQueryError,
    Problems,
    ReadLog,
)
from agents_dispatcher.domain.run import RunId

RUN = RunId("5c7d8e9f-0a1b-4c2d-8e3f-4a5b6c7d8e9f")


class SpySource:
    """A log source that remembers the question and answers with a scripted file count."""

    def __init__(self, files: int) -> None:
        """Answer with `files` listed files."""
        self.files = files
        self.asked: list[LogQuery] = []

    def read(self, query: LogQuery, cancelled: Callable[[], bool]) -> LogAnswer:
        """Remember the query and answer with no records."""
        del cancelled
        self.asked.append(query)
        return LogAnswer(
            (),
            truncated=False,
            bytes_bound_hit=False,
            damaged=Problems(),
            unknown_version=Problems(),
            notes=(),
            files_listed=self.files,
        )


class SpyRuns:
    """A run directory that remembers how often it was asked."""

    def __init__(self, *, known: bool) -> None:
        """Know the run or not."""
        self.known = known
        self.asked = 0

    def knows(self, run_id: RunId) -> bool:
        """Say whether the run is known, and count the question."""
        self.asked += 1
        return self.known and run_id == RUN


def make(source: SpySource, runs: SpyRuns) -> ReadLog:
    """Return the use case with the shipped bounds."""
    return ReadLog(
        source=source, runs=runs, default_items=200, max_items=2000, answer_bytes=16777216
    )


class BoundsTests(unittest.TestCase):
    """What the use case asks of the source."""

    def test_no_limit_asks_for_the_default_and_a_bound_in_bytes(self) -> None:
        """The settings decide when the caller says nothing."""
        source = SpySource(1)
        result = make(source, SpyRuns(known=True)).read()
        self.assertEqual(source.asked[0].limit, 200, "the default limit")
        self.assertEqual(source.asked[0].answer_bytes, 16777216, "the byte bound of the settings")
        self.assertEqual(result.limit, 200, "the limit used is told")

    def test_a_limit_outside_one_to_the_maximum_is_refused_before_any_read(self) -> None:
        """Zero and above the maximum are both refused naming the bound."""
        for limit in (0, -1, 2001):
            source = SpySource(1)
            with self.subTest(limit=limit), self.assertRaises(LogQueryError, msg=str(limit)):
                make(source, SpyRuns(known=True)).read(limit=limit)
            self.assertEqual(source.asked, [], "nothing was read")

    def test_the_limits_one_and_the_maximum_are_accepted(self) -> None:
        """Both ends of the allowed range are valid."""
        for limit in (1, 2000):
            result = make(SpySource(1), SpyRuns(known=True)).read(limit=limit)
            self.assertEqual(result.limit, limit, f"limit {limit} is used as given")

    def test_an_empty_window_is_refused(self) -> None:
        """`since` at or after `until` can match nothing."""
        for since, until in ((10.0, 10.0), (11.0, 10.0)):
            with self.subTest(since=since, until=until), self.assertRaises(LogQueryError):
                make(SpySource(1), SpyRuns(known=True)).read(since=since, until=until)

    def test_an_empty_component_is_refused(self) -> None:
        """An empty name matches no record."""
        with self.assertRaises(LogQueryError, msg="empty component"):
            make(SpySource(1), SpyRuns(known=True)).read(component="")


class UnknownRunTests(unittest.TestCase):
    """The store is asked only when a run has no log file."""

    def test_a_run_with_log_files_is_shown_without_asking_the_store(self) -> None:
        """A broken or missing store must not hide a log that exists."""
        runs = SpyRuns(known=False)
        make(SpySource(2), runs).read(run_id=RUN)
        self.assertEqual(runs.asked, 0, "the store was not asked")

    def test_a_run_without_files_that_the_store_knows_is_an_empty_answer(self) -> None:
        """Known and silent is not an error."""
        result = make(SpySource(0), SpyRuns(known=True)).read(run_id=RUN)
        self.assertEqual(result.answer.records, (), "no records")

    def test_a_run_without_files_that_the_store_does_not_know_is_unknown(self) -> None:
        """Neither the log nor the store has heard of it."""
        with self.assertRaises(UnknownRunError, msg="unknown run"):
            make(SpySource(0), SpyRuns(known=False)).read(run_id=RUN)

    def test_the_daily_source_never_asks_the_store(self) -> None:
        """No run, no question."""
        runs = SpyRuns(known=False)
        make(SpySource(0), runs).read()
        self.assertEqual(runs.asked, 0, "the store was not asked")


if __name__ == "__main__":
    unittest.main()
