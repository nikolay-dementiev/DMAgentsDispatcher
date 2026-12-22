"""Tests of `agentsd list`: the stored runs, newest first, as the command prints them."""

import unittest

from agents_dispatcher.application.errors import RunStoreError
from agents_dispatcher.application.run_listing import ListLimitError
from agents_dispatcher.application.settings import SettingsError
from agents_dispatcher.domain.run import RunState
from tests.support.cli_book import Book, invoke, listed_run
from tests.support.cli_failure import failure_of
from tests.support.reply import reply_success
from tests.support.run_spies import RUN_ID

OTHER = "7a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"


def book_with(*, truncated: bool = False) -> Book:
    """Return a book whose account has two runs."""
    book = Book()
    book.run_listing.runs = (
        listed_run(),
        listed_run(
            run_id=OTHER, state=RunState.RUNNING, reason=None, finished_at=None, task="refactor"
        ),
    )
    book.run_listing.truncated = truncated
    return book


class ListPayloadTests(unittest.TestCase):
    """What the object holds."""

    def test_it_prints_the_runs_the_count_the_limit_and_whether_more_exist(self) -> None:
        """One closed object; each run carries its facts and its times in UTC."""
        outcome = invoke(["list"], book_with())
        shown = reply_success(outcome.stdout)
        self.assertEqual(outcome.code, 0, msg="a read succeeds")
        self.assertEqual(
            (shown["count"], shown["limit"], shown["truncated"]),
            (2, 20, False),
            msg="count, limit, truncated",
        )
        self.assertEqual(
            shown["runs"][0],
            {
                "run_id": RUN_ID.value,
                "task": "add a greeting file",
                "task_type": "implement",
                "mode": "write",
                "provider": "anthropic",
                "state": "TERMINAL",
                "reason": "COMPLETED",
                "branch": RUN_ID.branch_name,
                "accepted_at": "2023-11-14T22:13:20Z",
                "finished_at": "2023-11-14T22:14:32Z",
                "caller_ref": None,
            },
            msg="a finished run as the object shows it",
        )

    def test_an_unfinished_run_has_no_reason_and_no_end_time(self) -> None:
        """Null, not missing."""
        run = reply_success(invoke(["list"], book_with()).stdout)["runs"][1]
        self.assertEqual(
            (run["state"], run["reason"], run["finished_at"]),
            ("RUNNING", None, None),
            msg="state, reason and end time of a running run",
        )

    def test_the_order_is_the_one_the_use_case_gave(self) -> None:
        """The command does not reorder."""
        runs = reply_success(invoke(["list"], book_with()).stdout)["runs"]
        self.assertEqual(
            [run["run_id"] for run in runs],
            [RUN_ID.value, OTHER],
            msg="as given",
        )

    def test_truncation_is_reported(self) -> None:
        """The flag comes from the use case."""
        shown = reply_success(invoke(["list"], book_with(truncated=True)).stdout)
        self.assertTrue(shown["truncated"], msg="more runs exist")

    def test_no_runs_is_an_empty_list_and_exit_0(self) -> None:
        """A fresh account is not an error."""
        outcome = invoke(["list"], Book())
        self.assertEqual(outcome.code, 0, msg="nothing is wrong")
        shown = reply_success(outcome.stdout)
        self.assertEqual((shown["runs"], shown["count"]), ([], 0), msg="no runs")


class ListArgumentTests(unittest.TestCase):
    """What the flags ask of the use case."""

    def test_no_flag_asks_for_no_filter_and_the_default_limit(self) -> None:
        """Everything is left to the settings."""
        book = book_with()
        invoke(["list"], book)
        self.assertEqual(
            book.run_listing.asked,
            [
                {
                    "state": None,
                    "provider": None,
                    "task_type": None,
                    "caller_ref": None,
                    "limit": None,
                }
            ],
            msg="an unfiltered question",
        )

    def test_every_flag_reaches_the_use_case(self) -> None:
        """State by name, the others as given."""
        book = book_with()
        invoke(
            [
                "list",
                "--state",
                "TERMINAL",
                "--provider",
                "openai",
                "--task",
                "review",
                "--limit",
                "5",
            ],
            book,
        )
        self.assertEqual(
            book.run_listing.asked,
            [
                {
                    "state": RunState.TERMINAL,
                    "provider": "openai",
                    "task_type": "review",
                    "caller_ref": None,
                    "limit": 5,
                }
            ],
            msg="the filters and the limit",
        )

    def test_an_unknown_state_is_refused_naming_the_choices_and_exit_2(self) -> None:
        """No question is asked of the store."""
        book = book_with()
        outcome = invoke(["list", "--state", "BOGUS"], book)
        self.assertEqual(outcome.code, 2, msg="invalid input")
        self.assertEqual(failure_of(outcome.stdout)["code"], "INVALID_ARGUMENT", msg="the code")
        self.assertIn("TERMINAL", outcome.stderr, msg="the valid states are named")
        self.assertEqual(book.run_listing.asked, [], msg="nothing was read")

    def test_a_limit_that_is_not_a_number_is_refused_with_exit_2(self) -> None:
        """Argparse's own refusal."""
        outcome = invoke(["list", "--limit", "many"], book_with())
        self.assertEqual(outcome.code, 2, msg="invalid input")
        self.assertEqual(failure_of(outcome.stdout)["code"], "INVALID_ARGUMENT", msg="the code")

    def test_a_limit_the_settings_do_not_allow_is_invalid_argument_and_exit_2(self) -> None:
        """The use case refuses, the command words it as an argument problem."""
        book = book_with()
        book.run_listing.error = ListLimitError("limit must be between 1 and 200, got 999")
        outcome = invoke(["list", "--limit", "999"], book)
        self.assertEqual(outcome.code, 2, msg="invalid input")
        self.assertEqual(failure_of(outcome.stdout)["code"], "INVALID_ARGUMENT", msg="the code")
        self.assertIn("between 1 and 200", outcome.stderr, msg="the bound is told")


class ListBoundaryTests(unittest.TestCase):
    """What the command needs, and what it does when the account cannot be read."""

    def test_no_run_services_are_built(self) -> None:
        """Listing works when the services (and so the store) cannot be built."""
        book = book_with()
        book.factory_error = RuntimeError("the store cannot be created")
        outcome = invoke(["list"], book)
        self.assertEqual(outcome.code, 0, msg="listing does not depend on the full services")
        self.assertEqual(book.factory_calls, 0, msg="the services were never built")
        self.assertEqual(book.listing_factory_calls, 1, msg="the lister was built once")

    def test_help_builds_no_lister(self) -> None:
        """Help works with a broken account."""
        book = book_with()
        invoke(["list", "--help"], book)
        self.assertEqual(book.listing_factory_calls, 0, msg="nothing was built for help")

    def test_an_unreadable_store_is_a_run_store_error_and_exit_1(self) -> None:
        """The cause is on stderr and the code in the object."""
        book = book_with()
        book.run_listing.error = RunStoreError("run store: cannot read /state/runs.sqlite3")
        outcome = invoke(["list"], book)
        self.assertEqual(outcome.code, 1, msg="a failure")
        self.assertEqual(failure_of(outcome.stdout)["code"], "RUN_STORE_ERROR", msg="the code")
        self.assertIn("/state/runs.sqlite3", outcome.stderr, msg="the path is told")

    def test_settings_that_cannot_be_loaded_are_a_settings_error_and_exit_1(self) -> None:
        """Building the lister reads the settings; a failure there is reported."""
        book = book_with()
        book.listing_factory_error = SettingsError("settings: cannot read the file")
        outcome = invoke(["list"], book)
        self.assertEqual(outcome.code, 1, msg="a failure")
        self.assertEqual(failure_of(outcome.stdout)["code"], "SETTINGS_ERROR", msg="the code")


class ListTextTests(unittest.TestCase):
    """The text form is for a person and changes no exit code."""

    def test_the_headline_counts_the_runs_and_the_members_follow(self) -> None:
        """Same answer, same code, one headline."""
        outcome = invoke(["list", "--format", "text"], book_with())
        self.assertEqual(outcome.code, 0, msg="the format changes no exit code")
        self.assertTrue(
            outcome.stdout.startswith("2 runs (newest first)\n"), msg="the headline counts runs"
        )
        self.assertIn("add a greeting file", outcome.stdout, msg="the task is shown")

    def test_a_truncated_list_names_the_bound_it_stopped_at(self) -> None:
        """Only that more runs exist and where the list stopped: the bound may be the maximum."""
        outcome = invoke(["list", "--format", "text"], book_with(truncated=True))
        headline = outcome.stdout.splitlines()[0]
        self.assertIn("more runs exist beyond the limit of 20", headline, msg="the bound is named")
        self.assertNotIn("raise", headline, msg="no advice that may be impossible to follow")

    def test_a_task_with_control_characters_cannot_move_the_cursor(self) -> None:
        """Text that came from a run is escaped."""
        book = Book()
        book.run_listing.runs = (listed_run(task="x\x1b[2Jy"),)
        outcome = invoke(["list", "--format", "text"], book)
        self.assertNotIn("\x1b", outcome.stdout, msg="no raw escape character")


if __name__ == "__main__":
    unittest.main()
