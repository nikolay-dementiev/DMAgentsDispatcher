"""A failure of `run` while it follows its run names the run, on stdout and on stderr.

Owner decision 2026-12-01: when `run` fails after the run exists, it names the run so that the
caller can follow it. The failure object gains a `run_id` member beside `error`. This module
covers a failure raised once the start has answered. A start that stored nothing and the
rejection object stay as they were.
"""

import io
import json
import shlex
import unittest
from dataclasses import replace
from typing import TextIO

from agents_dispatcher.adapters.system.thread_warnings import ThreadWarnings
from agents_dispatcher.application.errors import (
    InputTooLargeError,
    NoProviderEligibleError,
    ReportUnavailableError,
    RunStoreError,
    StartInterruptedError,
    StorageFullError,
)
from agents_dispatcher.application.failures import describe
from agents_dispatcher.application.public_views import rejection_payload
from agents_dispatcher.application.run_queries import ReportResult, WaitResult
from agents_dispatcher.domain.routing import Rejected
from agents_dispatcher.domain.run import TerminalReason
from agents_dispatcher.interfaces.cli.app import main
from tests.support.cli_book import (
    PENDING,
    Book,
    FakeReport,
    FakeStart,
    FakeStop,
    FakeWait,
    FixedVersion,
    Outcome,
    ended,
    invoke,
    make_report,
    report_text,
)
from tests.support.cli_failure import failure_reply
from tests.support.quiet import NoAttention
from tests.support.reply import reply_error, success_reply
from tests.support.routing import REFUSED
from tests.support.run_spies import RUN_ID

ID = RUN_ID.value
SUBMIT = ["--repo", "/work/example", "--task", "add a function"]
RUN = ["run", *SUBMIT]
START = ["start", "--provider", "codex", *SUBMIT]
LOCKED = "database is locked"
FOLLOW = f"follow it with 'agentsd status {ID}' or 'agentsd report {ID}'"
END = f", or end it with 'agentsd stop {ID} --reason interrupted'"


def printed(code: str, message: str, operation: str = "run", **further: object) -> str:
    """Return the exact stdout of a failure, with the further members of its error."""
    return failure_reply(operation, {"code": code, "message": message, **further})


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
        self.assertEqual(outcome.code, 1, msg="the exit code of the failure's kind")
        self.assertEqual(
            outcome.stdout, printed("RUN_STORE_ERROR", LOCKED, run_id=ID), msg="object with run"
        )

    def test_a_failure_while_reading_the_report_names_the_run(self) -> None:
        """The report read raises after the run ended."""
        book = stored(None)
        book.report.error = ReportUnavailableError("no report was stored")
        outcome = invoke(RUN, book)
        self.assert_names_the_run(outcome, 25, "REPORT_UNAVAILABLE", "no report was stored")

    def test_a_message_that_names_the_run_is_not_prefixed_with_it(self) -> None:
        """What the report service says about an ended run without a report: named once."""
        message = f"run {ID} ended but no report was stored for it"
        book = stored(None)
        book.report.error = ReportUnavailableError(message)
        outcome = invoke(RUN, book)
        self.assertEqual(outcome.code, 25, msg="the report is unavailable")
        self.assertEqual(
            outcome.stdout, printed("REPORT_UNAVAILABLE", message, run_id=ID), msg="object with run"
        )
        self.assertEqual(outcome.stderr, f"agentsd: error: {message}; {FOLLOW}\n", msg="once")

    def test_a_stored_report_that_is_not_an_object_names_the_run(self) -> None:
        """The report is read and refused."""
        outcome = invoke(RUN, stored("[1, 2]"))
        message = reply_error(outcome.stdout)["message"]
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
        self.assertEqual(reply_error(outcome.stdout)["message"], "bad\x1b[2J text", msg="exact")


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


class StopHintTests(unittest.TestCase):
    """A user who interrupted and got no confirmed stop is told how to end the run."""

    def test_an_interrupt_without_a_confirmed_stop_names_the_stop_command(self) -> None:
        """The stop failed, was never sent before a failure, or the report was missing."""
        never_sent = Book()
        no_report = stored(None)

        def lost() -> WaitResult:
            never_sent.scope.flag.value = True
            raise RunStoreError(LOCKED)

        def ended_while_interrupted() -> WaitResult:
            no_report.scope.flag.value = True
            return ended(TerminalReason.COMPLETED)

        never_sent.wait.steps = [lost]
        no_report.wait.steps = [ended_while_interrupted]
        missing = f"run {ID} ended without a stored report"
        cases = (
            ("stop failed", stop_fails(), 1, "RUN_STORE_ERROR", LOCKED, late_line(LOCKED)),
            ("stop never sent", never_sent, 0, "RUN_STORE_ERROR", LOCKED, late_line(LOCKED)),
            ("no report", no_report, 0, "NO_STORED_REPORT", missing,
             f"agentsd: error: {missing}; {FOLLOW}\n"),
        )  # fmt: skip
        for name, book, stops, code, message, line in cases:
            with self.subTest(name):
                outcome = invoke(RUN, book)
                self.assertEqual(outcome.code, 1, msg="the exit code is unchanged")
                self.assertEqual(
                    outcome.stdout, printed(code, message, run_id=ID), msg="the object too"
                )
                self.assertEqual(outcome.stderr, line[:-1] + END + "\n", msg="how to end it")
                self.assertEqual(len(book.stop.calls), stops, msg="the stop requests sent")

    def test_a_confirmed_stop_needs_no_stop_command(self) -> None:
        """The stop got through, then the wait failed: following the run is all that is left."""
        book = Book()

        def interrupted() -> WaitResult:
            book.scope.flag.value = True
            return PENDING

        book.wait.steps = [interrupted, RunStoreError(LOCKED)]
        outcome = invoke(RUN, book)
        self.assertEqual(len(book.stop.calls), 1, msg="the stop was sent and answered")
        self.assertEqual(outcome.stderr, late_line(LOCKED), msg="no stop command")

    def test_the_stop_command_runs_as_printed(self) -> None:
        """A caller can copy the command: the command line accepts it and asks for the stop."""
        printed_line = invoke(RUN, stop_fails()).stderr
        command = printed_line.split("or end it with '")[1].split("'")[0]
        book = Book()
        outcome = invoke(shlex.split(command)[1:], book)
        self.assertEqual(outcome.code, 0, msg=outcome.stderr)
        self.assertEqual(len(book.stop.calls), 1, msg="the stop was asked for")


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


class Refusing(io.StringIO):
    """A stream whose reader is gone: every write fails."""

    def write(self, _text: str, /) -> int:
        """Refuse the write the way a closed pipe does."""
        raise BrokenPipeError(32, "Broken pipe")


class BrokenStreamTests(unittest.TestCase):
    """A stream that fails leaves one object on stdout, and the run named where it can be."""

    GONE = "unexpected BrokenPipeError: [Errno 32] Broken pipe"

    def run_with(self, book: Book, stdout: TextIO, stderr: TextIO, argv: list[str] = RUN) -> int:
        """Run a command, `run` by default, on the given streams and return its exit code."""
        return main(
            argv,
            stdout,
            stderr,
            FixedVersion(),
            book.services,
            book.scope,
            warnings=ThreadWarnings(),
            attention=NoAttention(),
        )

    def test_a_failing_stderr_leaves_one_object_on_stdout(self) -> None:
        """The failure cannot be told on stderr; stdout is not printed a second time."""
        stdout = io.StringIO()
        with self.assertRaises(BrokenPipeError, msg="stderr has nowhere to report itself"):
            self.run_with(wait_fails(RunStoreError(LOCKED)), stdout, Refusing())
        self.assertEqual(
            stdout.getvalue(), printed("RUN_STORE_ERROR", LOCKED, run_id=ID), msg="one object"
        )

    def test_a_printed_report_stays_the_only_object(self) -> None:
        """The line about a run that did not complete fails after the report is out."""
        text = report_text(make_report(TerminalReason.STOPPED))
        book = Book(
            wait=FakeWait([ended(TerminalReason.STOPPED)]),
            report=FakeReport(result=ReportResult(report_json=text, pending=None)),
        )
        stdout = io.StringIO()
        with self.assertRaises(BrokenPipeError, msg="stderr has nowhere to report itself"):
            self.run_with(book, stdout, Refusing())
        expected = success_reply("run", json.loads(text), ok=False)
        self.assertEqual(stdout.getvalue(), expected, msg="the report and nothing after it")

    def test_a_failing_stdout_still_names_the_run_on_stderr(self) -> None:
        """The object cannot be printed; the run and its cause are written, then the stream's."""
        stderr = io.StringIO()
        code = self.run_with(wait_fails(RunStoreError(LOCKED)), Refusing(), stderr)
        self.assertEqual(code, 1, msg="a failure, not a traceback")
        self.assertEqual(
            stderr.getvalue(),
            late_line(LOCKED) + f"agentsd: error: {self.GONE}\n",
            msg="run and cause first",
        )

    def test_a_report_that_cannot_be_printed_names_the_run(self) -> None:
        """The run completed; its report never reached the caller."""
        stderr = io.StringIO()
        text = report_text(make_report(TerminalReason.COMPLETED))
        code = self.run_with(stored(text), Refusing(), stderr)
        self.assertEqual(code, 1, msg="a failure, not a traceback")
        self.assertEqual(stderr.getvalue(), late_line(self.GONE), msg="run and follow-up")

    def test_a_rejection_that_cannot_be_printed_is_still_said_on_stderr(self) -> None:
        """No provider is eligible and stdout is gone: the reason stays visible."""
        rejected = Rejected((REFUSED,), task_type="audit")
        failure = describe(NoProviderEligibleError(rejected))
        for argv in (START, RUN):
            with self.subTest(command=argv[0]):
                book = Book(start=FakeStart(error=NoProviderEligibleError(rejected)))
                stderr = io.StringIO()
                code = self.run_with(book, Refusing(), stderr, argv)
                self.assertEqual(code, 1, msg="the answer was not delivered")
                self.assertEqual(
                    stderr.getvalue(),
                    f"agentsd: error: {failure.text}\nagentsd: error: {self.GONE}\n",
                    msg="the rejection, then the stream",
                )

    def test_a_text_report_that_cannot_be_encoded_is_followed_by_the_failure(self) -> None:
        """Nothing of the report left the process, so the failure object is still printed."""
        report = replace(make_report(TerminalReason.COMPLETED), result_text="caf\u00e9")
        raw = io.BytesIO()
        stdout = io.TextIOWrapper(raw, encoding="ascii", newline="\n", write_through=True)
        argv = [*RUN, "--format", "text"]
        code = self.run_with(stored(report_text(report)), stdout, io.StringIO(), argv)
        self.assertEqual(code, 1, msg="a failure")
        shown = raw.getvalue().decode("ascii")
        self.assertTrue(shown.startswith("error FAILURE\n"), msg=shown)
        self.assertIn("UnicodeEncodeError", shown, msg="why the report is missing")
        self.assertTrue(shown.endswith(f"run_id: {ID}\n"), msg="the run is named")


class UnchangedTests(unittest.TestCase):
    """A start that stored no run names none, as before."""

    def test_a_start_that_stored_nothing_is_as_it_was(self) -> None:
        """`start` and `run`, when the start raises: the object and the line, byte for byte."""
        cases: tuple[tuple[Exception, int], ...] = (
            (RunStoreError(LOCKED), 1),
            (StorageFullError("below storage.free_floor_bytes"), 1),
            (InputTooLargeError("the task is 11 bytes; the bound is 10"), 2),
        )
        for argv in (START, RUN):
            for error, exit_code in cases:
                with self.subTest(command=argv[0], error=type(error).__name__):
                    failure = describe(error)
                    outcome = invoke(argv, Book(start=FakeStart(error=error)))
                    self.assertEqual(outcome.code, exit_code, msg="the exit code")
                    self.assertEqual(
                        outcome.stdout,
                        printed(failure.code, failure.text, argv[0]),
                        msg="no run_id",
                    )
                    self.assertEqual(
                        outcome.stderr, f"agentsd: error: {failure.text}\n", msg="the line"
                    )

    def test_the_rejection_object_is_as_it_was(self) -> None:
        """`error` and `rejection`, nothing else, for both commands."""
        rejected = Rejected((REFUSED,), task_type="audit")
        failure = describe(NoProviderEligibleError(rejected))
        rejection = rejection_payload(rejected)
        for argv in (START, RUN):
            with self.subTest(command=argv[0]):
                book = Book(start=FakeStart(error=NoProviderEligibleError(rejected)))
                outcome = invoke(argv, book)
                self.assertEqual(outcome.code, 20, msg="a rejection")
                expected = printed(failure.code, failure.text, argv[0], rejection=rejection)
                self.assertEqual(outcome.stdout, expected, msg="no run_id")


if __name__ == "__main__":
    unittest.main()
