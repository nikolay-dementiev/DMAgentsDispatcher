"""The `ListRuns` use case: defaults, bounds, truncation and the bound on the task text."""

import unittest
from dataclasses import dataclass, field, replace

from agents_dispatcher.application.run_listing import ListedRun, ListRuns, RunListQuery
from agents_dispatcher.domain.routing import TaskMode
from agents_dispatcher.domain.run import RunId, RunState

DEFAULT_ITEMS = 3
MAX_ITEMS = 5
SUMMARY_BYTES = 40


def listed(index: int, task: str = "a task") -> ListedRun:
    """Return a stored-run row for the index; ids differ in their first digit."""
    run_id = RunId(f"{index}f2b8c1e-5d4a-4b7e-9c3a-1f2e3d4c5b6a")
    return ListedRun(
        run_id=run_id,
        task=task,
        task_type="implement",
        mode=TaskMode.WRITE,
        provider="anthropic",
        state=RunState.ACCEPTED,
        reason=None,
        branch=run_id.branch_name,
        accepted_at=1_700_000_000.0 + index,
        finished_at=None,
    )


@dataclass
class SpyLister:
    """Answers with its rows, cut to the limit asked, and keeps the queries."""

    rows: tuple[ListedRun, ...] = ()
    asked: list[RunListQuery] = field(default_factory=list)

    def recent(self, query: RunListQuery) -> tuple[ListedRun, ...]:
        """Record the query and answer like a store."""
        self.asked.append(query)
        return self.rows[: query.limit]


def make(lister: SpyLister) -> ListRuns:
    """Return the use case over the spy."""
    return ListRuns(
        lister=lister, summary_bytes=SUMMARY_BYTES, default_items=DEFAULT_ITEMS, max_items=MAX_ITEMS
    )


class ListRunsTests(unittest.TestCase):
    """The rules the use case adds to the store's answer."""

    def test_no_limit_means_the_default_and_the_listing_says_so(self) -> None:
        """The answer states the limit it used."""
        spy = SpyLister(tuple(listed(index) for index in range(2)))
        listing = make(spy).recent()
        self.assertEqual(listing.limit, DEFAULT_ITEMS, msg="the default limit")
        self.assertEqual(len(listing.runs), 2, msg="all runs")
        self.assertFalse(listing.truncated, msg="nothing was left out")

    def test_it_asks_for_one_row_more_than_the_limit_to_know_about_truncation(self) -> None:
        """More rows than the limit mean the list is cut."""
        spy = SpyLister(tuple(listed(index) for index in range(6)))
        listing = make(spy).recent(limit=2)
        self.assertEqual(spy.asked[0].limit, 3, msg="limit plus one is asked for")
        self.assertEqual(len(listing.runs), 2, msg="only the limit is shown")
        self.assertTrue(listing.truncated, msg="a further run exists")

    def test_exactly_the_limit_is_not_truncated(self) -> None:
        """No further run, no flag."""
        spy = SpyLister(tuple(listed(index) for index in range(2)))
        self.assertFalse(make(spy).recent(limit=2).truncated, msg="all runs were shown")

    def test_filters_reach_the_lister(self) -> None:
        """The use case passes what it was given."""
        spy = SpyLister()
        make(spy).recent(state=RunState.TERMINAL, provider="openai", task_type="review")
        query = spy.asked[0]
        self.assertEqual(
            (query.state, query.provider, query.task_type),
            (RunState.TERMINAL, "openai", "review"),
            msg="the filters",
        )

    def test_the_caller_reference_filters_and_stays_on_the_listed_run(self) -> None:
        """The filter reaches the lister and the bounded row keeps the member."""
        spy = SpyLister((replace(listed(1), caller_ref="job-1"),))
        listing = make(spy).recent(caller_ref="job-1")
        self.assertEqual(spy.asked[0].caller_ref, "job-1", msg="the filter")
        self.assertEqual(listing.runs[0].caller_ref, "job-1", msg="kept on the row")

    def test_a_limit_below_one_or_above_the_maximum_is_refused_before_any_read(self) -> None:
        """The bounds are the settings'."""
        spy = SpyLister()
        for bad in (0, -1, MAX_ITEMS + 1):
            with self.assertRaises(ValueError, msg=f"limit {bad} is refused") as caught:
                make(spy).recent(limit=bad)
            self.assertIn(str(MAX_ITEMS), str(caught.exception), msg="the maximum is named")
        self.assertEqual(spy.asked, [], msg="the store was not asked")

    def test_the_maximum_itself_is_allowed(self) -> None:
        """The bound is inclusive."""
        self.assertEqual(make(SpyLister()).recent(limit=MAX_ITEMS).limit, MAX_ITEMS, msg="max")

    def test_a_long_task_is_cut_to_the_summary_bound(self) -> None:
        """A list never carries a whole task text."""
        spy = SpyLister((listed(1, task="x" * 500),))
        shown = make(spy).recent().runs[0].task
        self.assertLessEqual(len(shown.encode("utf-8")), SUMMARY_BYTES, msg="bounded")
        self.assertTrue(shown.startswith("xxx"), msg="its start is kept")


if __name__ == "__main__":
    unittest.main()
