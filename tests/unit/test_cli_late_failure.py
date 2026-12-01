"""A failure of `run` after the run exists names the run, on stdout and on stderr.

Owner decision 2026-12-01: when `run` fails after the run exists, it names the run so that the
caller can follow it. The failure object gains a `run_id` member beside `error`. A failure before
the run exists, every failure of `start` and the rejection object stay as they were.
"""

import json
import unittest

from agents_dispatcher.application.errors import (
    LaunchLostError,
    NoProviderEligibleError,
    ReportUnavailableError,
    RunStoreError,
    StartInterruptedError,
)
from agents_dispatcher.application.failures import describe
from agents_dispatcher.application.public_views import rejection_payload
from agents_dispatcher.application.run_queries import ReportResult, WaitResult
from agents_dispatcher.domain.routing import Rejected
from agents_dispatcher.domain.run import TerminalReason
from tests.support.cli_book import (
    PENDING,
    Book,
    FakeReport,
    FakeStart,
    FakeStop,
    FakeWait,
    Outcome,
    ended,
    invoke,
)
from tests.support.routing import REFUSED
from tests.support.run_spies import RUN_ID

ID = RUN_ID.value
SUBMIT = ["--repo", "/work/example", "--task", "add a function"]
RUN = ["run", *SUBMIT]
START = ["start", "--provider", "codex", *SUBMIT]
LOCKED = "database is locked"
FOLLOW = f"follow it with 'agentsd status {ID}' or 'agentsd report {ID}'"


def printed(code: str, message: str, **beside: object) -> str:
    """Return the exact stdout of a failure object with the given members beside `error`."""
    return json.dumps({"error": {"code": code, "message": message}, **beside}, indent=2) + "\n"


def late_line(message: str) -> str:
    """Return the stderr line of a failure raised after the run exists."""
    return f"agentsd: error: run {ID}: {message}; {FOLLOW}\n"


def wait_fails(error: Exception) -> Book:
    """Return a book whose second look at the started run raises."""
    return Book(wait=FakeWait([PENDING, error]))


def stop_fails() -> Book:
    """Return a book whose run is interrupted once and whose stop request raises."""
    book = Book(stop=FakeStop(error=RunStoreError(LOCKED)))

    def interrupted() -> WaitResult:
        book.scope.flag.value = True
        return PENDING

    book.wait.steps = [interrupted]
    return book


def stored(text: str | None) -> Book:
    """Return a book whose run completed and whose stored report is `text`."""
    return Book(
        wait=FakeWait([ended(TerminalReason.COMPLETED)]),
        report=FakeReport(result=ReportResult(report_json=text, pending=None)),
    )


class RaisedAfterTheStartTests(unittest.TestCase):
    """Each call that follows the started run can raise; the run is named every time."""

    def assert_names_the_run(
        self, outcome: Outcome, exit_code: int, code: str, message: str
    ) -> None:
        """Check the exit code, the one object on stdout and the stderr line."""
        self.assertEqual(outcome.code, exit_code, msg="the exit code of the failure's kind")
        self.assertEqual(outcome.stdout, printed(code, message, run_id=ID), msg="object with run")
        self.assertEqual(outcome.stderr, late_line(message), msg="run and follow-up on stderr")

    def test_a_failure_while_waiting_names_the_run(self) -> None:
        """The wait raises after the start."""
        outcome = invoke(RUN, wait_fails(RunStoreError(LOCKED)))
        self.assert_names_the_run(outcome, 1, "RUN_STORE_ERROR", LOCKED)

    def test_a_failure_of_the_stop_request_names_the_run(self) -> None:
        """The stop raises after the first interrupt."""
        book = stop_fails()
        outcome = invoke(RUN, book)
        self.assertEqual(len(book.stop.calls), 1, msg="the stop was asked for")
        self.assert_names_the_run(outcome, 1, "RUN_STORE_ERROR", LOCKED)

    def test_a_failure_while_reading_the_report_names_the_run(self) -> None:
        """The report read raises after the run ended."""
        book = stored(None)
        book.report.error = ReportUnavailableError("no report was stored")
        outcome = invoke(RUN, book)
        self.assert_names_the_run(outcome, 25, "REPORT_UNAVAILABLE", "no report was stored")

    def test_a_stored_report_that_is_not_an_object_names_the_run(self) -> None:
        """The report is read and refused."""
        outcome = invoke(RUN, stored("[1, 2]"))
        message = json.loads(outcome.stdout)["error"]["message"]
        self.assertIn("the stored report cannot be read", message, msg="what is wrong")
        self.assert_names_the_run(outcome, 25, "REPORT_UNAVAILABLE", message)

    def test_an_unexpected_failure_keeps_its_code_and_message(self) -> None:
        """Code and message are what they were; only the run is added."""
        outcome = invoke(RUN, wait_fails(RuntimeError("boom")))
        self.assert_names_the_run(outcome, 1, "FAILURE", "unexpected RuntimeError: boom")

    def test_terminal_controls_in_the_failure_text_are_escaped_on_stderr(self) -> None:
        """The object stays exact; the line for a person cannot move the cursor."""
        outcome = invoke(RUN, wait_fails(RunStoreError("bad\x1b[2J text")))
        self.assertNotIn("\x1b", outcome.stderr, msg="no raw ESC on stderr")
        self.assertIn("\\x1b", outcome.stderr, msg="shown as an escape")
        self.assertIn(ID, outcome.stderr, msg="the run is named")
        self.assertEqual(
            json.loads(outcome.stdout)["error"]["message"], "bad\x1b[2J text", msg="exact"
        )


class NamedPathsTests(unittest.TestCase):
    """The two failures that already named the run in their text carry the member too."""

    def test_an_interrupt_outside_the_signal_scope_carries_the_run_id(self) -> None:
        """The stderr line is unchanged: it already names the run and how to follow it."""

        def interrupted() -> WaitResult:
            raise KeyboardInterrupt

        outcome = invoke(RUN, Book(wait=FakeWait([interrupted])))
        failure = describe(StartInterruptedError(RUN_ID, "ignored"))
        self.assertEqual(outcome.code, 3, msg="the run is still pending")
        self.assertEqual(
            outcome.stdout, printed(failure.code, failure.text, run_id=ID), msg="object with run"
        )
        self.assertEqual(
            outcome.stderr, f"agentsd: error: {failure.text}\n", msg="the line as it was"
        )

    def test_a_run_without_a_stored_report_carries_the_run_id(self) -> None:
        """The line names the run once and says how to follow it."""
        outcome = invoke(RUN, stored(None))
        message = f"run {ID} ended without a stored report"
        self.assertEqual(outcome.code, 1, msg="a failure")
        self.assertEqual(
            outcome.stdout, printed("NO_STORED_REPORT", message, run_id=ID), msg="object with run"
        )
        self.assertEqual(outcome.stderr, f"agentsd: error: {message}; {FOLLOW}\n", msg="named once")


class TextFormTests(unittest.TestCase):
    """The text form of a late failure shows the run id."""

    def test_the_text_form_shows_the_run_id(self) -> None:
        """The headline, then every member of the object."""
        outcome = invoke([*RUN, "--format", "text"], wait_fails(RunStoreError(LOCKED)))
        self.assertEqual(outcome.code, 1, msg="the same exit code")
        self.assertEqual(
            outcome.stdout,
            f"error RUN_STORE_ERROR\ncode: RUN_STORE_ERROR\nmessage: {LOCKED}\nrun_id: {ID}\n",
            msg="the run is shown",
        )
        self.assertEqual(outcome.stderr, late_line(LOCKED), msg="the same line")


class UnchangedTests(unittest.TestCase):
    """What had no started run before still names none in a member."""

    def test_a_failure_before_the_run_exists_is_as_it_was(self) -> None:
        """`start`, and `run` before it has a run: the object and the line, byte for byte."""
        cases: tuple[tuple[Exception, int], ...] = (
            (RunStoreError(LOCKED), 1),
            (StartInterruptedError(RUN_ID, "ignored"), 3),
            (LaunchLostError(RUN_ID, "no acknowledgement in 30 s"), 17),
        )
        for argv in (START, RUN):
            for error, exit_code in cases:
                with self.subTest(command=argv[0], error=type(error).__name__):
                    failure = describe(error)
                    outcome = invoke(argv, Book(start=FakeStart(error=error)))
                    self.assertEqual(outcome.code, exit_code, msg="the exit code")
                    self.assertEqual(
                        outcome.stdout, printed(failure.code, failure.text), msg="no run_id"
                    )
                    self.assertEqual(
                        outcome.stderr, f"agentsd: error: {failure.text}\n", msg="the line"
                    )

    def test_the_rejection_object_is_as_it_was(self) -> None:
        """`error` and `rejection`, nothing else, for both commands."""
        rejected = Rejected((REFUSED,), task_type="audit")
        failure = describe(NoProviderEligibleError(rejected))
        expected = printed(failure.code, failure.text, rejection=rejection_payload(rejected))
        for argv in (START, RUN):
            with self.subTest(command=argv[0]):
                book = Book(start=FakeStart(error=NoProviderEligibleError(rejected)))
                outcome = invoke(argv, book)
                self.assertEqual(outcome.code, 20, msg="a rejection")
                self.assertEqual(outcome.stdout, expected, msg="no run_id")


if __name__ == "__main__":
    unittest.main()
