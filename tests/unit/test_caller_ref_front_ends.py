"""The caller reference on the command line and over MCP: taken in, checked and shown."""

import unittest
from dataclasses import replace

from tests.support.cli_book import Book, invoke, listed_run, make_status, make_summary
from tests.support.reply import reply_error, reply_success, success_of
from tests.support.run_spies import RUN_ID
from tests.unit.test_tool_endpoint import Rig, error_code

REF = "queue/eu.1:batch#4"
SUBMIT = ["--repo", "/work/example", "--task", "add a function"]
BAD = ("", "abc\n", "a\x1b[31m", "A" * 129)


def status_book(caller_ref: str | None) -> Book:
    """Return a book whose run carries `caller_ref`."""
    book = Book()
    view = make_status()
    book.status.result = replace(view, run=replace(make_summary(), caller_ref=caller_ref))
    return book


class CommandLineTests(unittest.TestCase):
    """`--caller-ref` on start, run and list."""

    def test_start_and_run_hand_the_reference_over(self) -> None:
        """Both commands build the same specification."""
        for command in ("start", "run"):
            with self.subTest(command=command):
                book = Book()
                invoke([command, *SUBMIT, "--caller-ref", REF], book)
                self.assertEqual([spec.caller_ref for spec in book.start.specs], [REF])

    def test_a_bad_reference_is_refused_before_anything_starts(self) -> None:
        """Exit code 2, and the refused text does not reach the terminal."""
        for command in ("start", "run"):
            for text in BAD:
                with self.subTest(command=command, text=text):
                    book = Book()
                    outcome = invoke([command, *SUBMIT, "--caller-ref", text], book)
                    self.assertEqual(outcome.code, 2, msg="invalid argument")
                    self.assertEqual(reply_error(outcome.stdout)["code"], "INVALID_ARGUMENT")
                    self.assertEqual(book.start.specs, [], msg="nothing started")
                    self.assertNotIn("\x1b", outcome.stdout + outcome.stderr, msg="not raw")

    def test_list_passes_the_filter_and_refuses_a_bad_one(self) -> None:
        """The same rule, so a filter that could never match is named as wrong."""
        book = Book()
        invoke(["list", "--caller-ref", REF], book)
        self.assertEqual(book.run_listing.asked[0]["caller_ref"], REF, msg="the filter")
        refused = invoke(["list", "--caller-ref", "abc\n"], book)
        self.assertEqual(refused.code, 2, msg="invalid argument")
        self.assertEqual(len(book.run_listing.asked), 1, msg="not asked")

    def test_status_and_list_show_it_or_null(self) -> None:
        """The member is always there."""
        for caller_ref in (REF, None):
            with self.subTest(caller_ref=caller_ref):
                book = status_book(caller_ref)
                book.run_listing.runs = (replace(listed_run(), caller_ref=caller_ref),)
                status = reply_success(invoke(["status", RUN_ID.value], book).stdout)
                listed = reply_success(invoke(["list"], book).stdout)["runs"][0]
                self.assertEqual(status["run"]["caller_ref"], caller_ref, msg="status")
                self.assertEqual(listed["caller_ref"], caller_ref, msg="list")


class ToolTests(unittest.TestCase):
    """The member `caller_ref` of route and start."""

    def test_route_and_start_hand_the_reference_over(self) -> None:
        """The same specification as the command line's."""
        rig = Rig()
        rig.call("route", {"repo": "/r", "task": "t", "caller_ref": REF})
        rig.call("start", {"repo": "/r", "task": "t", "provider": "anthropic", "caller_ref": REF})
        self.assertEqual([spec.caller_ref for spec in rig.book.start.specs], [REF, REF])

    def test_a_bad_reference_is_an_invalid_argument(self) -> None:
        """A final line feed does not pass the published pattern either."""
        for text in BAD:
            with self.subTest(text=text):
                rig = Rig()
                outcome = rig.call("route", {"repo": "/r", "task": "t", "caller_ref": text})
                self.assertEqual(error_code(outcome), "INVALID_ARGUMENT", msg="refused")
                self.assertEqual(rig.book.start.specs, [], msg="nothing started")

    def test_status_shows_it(self) -> None:
        """One payload for both front ends."""
        rig = Rig()
        rig.book.status.result = status_book(REF).status.result
        outcome = rig.call("status", {"run_id": RUN_ID.value})
        self.assertEqual(success_of(outcome.payload)["run"]["caller_ref"], REF)


if __name__ == "__main__":
    unittest.main()
