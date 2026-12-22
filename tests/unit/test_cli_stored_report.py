"""A stored report that is not a JSON object is a failure on the command line, as it is on MCP.

Owner decision 2026-11-22: `report` and `run` read the stored text through the
same check as the `report` tool. A damaged text is REPORT_UNAVAILABLE, exit 25; a valid text is
printed exactly as stored.
"""

import io
import json
import unittest

from agents_dispatcher.adapters.system.thread_warnings import ThreadWarnings
from agents_dispatcher.application.run_queries import ReportResult
from agents_dispatcher.domain.run import TerminalReason
from agents_dispatcher.interfaces.cli.app import main
from tests.support.cli_book import (
    Book,
    FakeReport,
    FakeWait,
    FixedVersion,
    ended,
    make_report,
)
from tests.support.quiet import NoAttention
from tests.support.reply import reply_error, reply_success
from tests.support.run_spies import RUN_ID

ID = RUN_ID.value
RUN = ["run", "--repo", "/work/example", "--task", "add a function"]
DAMAGED = ("[1, 2]", "not json at all", '"a string"', "null", "")


def run_command(argv: list[str], book: Book) -> tuple[int, str, str]:
    """Run a command against the fakes and return its exit code, stdout and stderr."""
    stdout, stderr = io.StringIO(), io.StringIO()
    code = main(
        argv,
        stdout,
        stderr,
        FixedVersion(),
        book.services,
        book.scope,
        warnings=ThreadWarnings(),
        attention=NoAttention(),
    )
    return code, stdout.getvalue(), stderr.getvalue()


def book_with(text: str) -> Book:
    """Return a book whose run completed and whose stored report is `text`."""
    return Book(
        wait=FakeWait([ended(TerminalReason.COMPLETED)]),
        report=FakeReport(result=ReportResult(report_json=text, pending=None)),
    )


class DamagedReportTests(unittest.TestCase):
    """Stored text that is not a JSON object."""

    def test_report_and_run_exit_twenty_five_with_the_failure_object(self) -> None:
        """Nothing damaged reaches stdout as if it were a report."""
        for argv in (["report", ID], RUN):
            for text in DAMAGED:
                with self.subTest(command=argv[0], text=text):
                    code, stdout, stderr = run_command(argv, book_with(text))
                    self.assertEqual(code, 25, msg="the report is unavailable")
                    document = reply_error(stdout)
                    self.assertEqual(document["code"], "REPORT_UNAVAILABLE", msg="the code")
                    named = ID if argv[0] == "run" else None
                    self.assertEqual(document.get("run_id"), named, msg="`run` names its run")
                    self.assertIn("stored report", stderr, msg="stderr says what is wrong")


class ValidReportTests(unittest.TestCase):
    """A valid stored report is inside the reply with the same members and values."""

    def test_the_answer_holds_every_stored_member_and_value_unchanged(self) -> None:
        """Numbers, text outside ASCII and a member this version does not know."""
        report = make_report(TerminalReason.COMPLETED).as_dict() | {
            "a_float": 0.1 + 0.2,
            "a_large_integer": 2**63 + 1,
            "not_ascii": "\u0437\u0432\u0456\u0442 \u2028 \U0001f600",
            "from_a_later_version": {"deep": [None, True, -0.0, 1e-9]},
        }
        text = json.dumps(report, separators=(",", ":"), ensure_ascii=False)
        for argv in (["report", ID], RUN):
            with self.subTest(command=argv[0]):
                code, stdout, stderr = run_command(argv, book_with(text))
                self.assertEqual(code, 0, msg="a completed run exits 0")
                found = reply_success(stdout)
                self.assertEqual(found, json.loads(text), msg="the same members and values")
                self.assertEqual(list(found), list(report), msg="in the stored order")
                self.assertEqual(stderr, "", msg="nothing on stderr")


if __name__ == "__main__":
    unittest.main()
