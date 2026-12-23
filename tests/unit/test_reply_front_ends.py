"""Every command answers with the envelope, and `ok` follows what happened."""

import io
import json
import unittest
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING, Any

from agents_dispatcher.adapters.system.thread_warnings import ThreadWarnings
from agents_dispatcher.application.errors import RunStoreError
from agents_dispatcher.application.quarantine_resolution import (
    QUARANTINE_FOLLOW_UP,
    Resolution,
    ResolutionOutcome,
)
from agents_dispatcher.application.reply import Notice
from agents_dispatcher.application.run_queries import ReportResult, WaitResult
from agents_dispatcher.domain.run import TerminalReason
from agents_dispatcher.interfaces.cli.app import main
from agents_dispatcher.interfaces.cli.catalogue import CATALOGUE
from tests.support.cli_book import (
    PENDING,
    Book,
    FakeQuarantine,
    FakeReport,
    FakeWait,
    FixedVersion,
    ended,
    invoke,
    make_report,
    make_status,
    report_text,
)
from tests.support.quiet import NoAttention
from tests.support.run_spies import RUN_ID

if TYPE_CHECKING:
    from collections.abc import Callable

ID = RUN_ID.value
MEMBERS = ["schema_version", "operation", "ok", "result", "warnings", "attention"]
SUBMIT = ["--repo", "r", "--task", "t"]
PRINTS_NO_REPLY = {(), ("help",), ("mcp",), ("mcp", "serve"), ("quarantine",), ("config",)}
COMMANDS: tuple[tuple[tuple[str, ...], list[str], str], ...] = (
    (("start",), ["start", *SUBMIT], "route"),
    (("start",), ["start", *SUBMIT, "--provider", "openai"], "start"),
    (("run",), ["run", *SUBMIT], "run"),
    (("status",), ["status", ID], "status"),
    (("wait",), ["wait", ID], "wait"),
    (("stop",), ["stop", ID, "--reason", "done"], "stop"),
    (("report",), ["report", ID], "report"),
    (("list",), ["list"], "list"),
    (("log",), ["log"], "log"),
    (("storage",), ["storage"], "storage"),
    (("gc",), ["gc"], "gc"),
    (("quarantine", "resolve"), ["quarantine", "resolve", ID], "quarantine.resolve"),
    (("config", "init"), ["config", "init"], "config.init"),
    (("config", "show"), ["config", "show"], "config.show"),
)


def resolved(*warnings: str) -> Book:
    """Build a book in which every command succeeds; a resolution settles with `warnings`."""
    notices = tuple(Notice(QUARANTINE_FOLLOW_UP, text) for text in warnings)
    result = Resolution(RUN_ID, ResolutionOutcome.SETTLED, warnings=notices)
    return Book(
        quarantine=FakeQuarantine(result=result),
        wait=FakeWait([ended(TerminalReason.COMPLETED)]),
    )


def document_of(argv: list[str], book: Book) -> tuple[int, dict[str, Any]]:
    """Run a command and return its exit code and the one document it printed."""
    outcome = invoke(argv, book)
    document = json.loads(outcome.stdout)
    if outcome.stdout != json.dumps(document, indent=2) + "\n":
        message = f"stdout is not exactly one document: {outcome.stdout!r}"
        raise AssertionError(message)
    return outcome.code, document


class EveryCommandTests(unittest.TestCase):
    """The catalogue of commands against the envelope."""

    def test_every_command_of_the_catalogue_is_covered_here(self) -> None:
        """A new command cannot arrive without its envelope case."""
        covered = {path for path, _, _ in COMMANDS}
        self.assertEqual(set(CATALOGUE) - PRINTS_NO_REPLY, covered, msg="no command is left out")

    def test_each_command_prints_one_envelope_that_names_the_operation(self) -> None:
        """Six members, one case, and the operation performed."""
        for _, argv, operation in COMMANDS:
            with self.subTest(argv=argv):
                code, document = document_of(argv, resolved())
                self.assertEqual(code, 0, msg="succeeds")
                self.assertEqual(list(document), MEMBERS, msg="the members")
                self.assertEqual(document["schema_version"], 1, msg="the version")
                self.assertEqual(document["operation"], operation, msg="what was performed")
                self.assertTrue(document["ok"], msg="all went well")
                self.assertEqual(list(document["result"]), ["success"], msg="one case")

    def test_a_refused_command_line_names_the_command_it_recognised(self) -> None:
        """A missing argument does not make the command unknown."""
        cases = (
            (["status"], "status"),
            (["start", "--task", "x"], "start"),
            (["quarantine", "resolve"], "quarantine.resolve"),
            (["list", "--nothing"], "list"),
            (["start", "--repo", ".", "--task", "x", "--bogus"], "route"),
            (["no-such-command"], None),
        )
        for argv, operation in cases:
            with self.subTest(argv=argv):
                code, document = document_of(argv, resolved())
                self.assertEqual(code, 2, msg="refused")
                self.assertEqual(document["operation"], operation, msg="the recognised word")
                self.assertFalse(document["ok"], msg="not ok")
                self.assertEqual(list(document["result"]), ["error"], msg="the error case")

    def test_a_submission_refused_after_parsing_names_the_operation_it_would_be(self) -> None:
        """A blank task without a provider is a refused `route`."""
        _, document = document_of(["start", "--repo", "r", "--task", " "], resolved())
        self.assertEqual(document["operation"], "route", msg="the operation")


class OkTests(unittest.TestCase):
    """`ok` is false whenever the exit code is neither 0 nor 3, and for a failed report."""

    def check_ok(self, argv: list[str], book: Book, code: int, *, ok: bool) -> dict[str, Any]:
        """Run a command and compare its exit code and `ok`; the call itself worked."""
        found, document = document_of(argv, book)
        self.assertEqual(found, code, msg=f"exit code of {argv}")
        self.assertIs(document["ok"], ok, msg=f"ok of {argv}")
        self.assertEqual(list(document["result"]), ["success"], msg=f"{argv} worked")
        return document

    def test_a_wait_follows_the_reason_the_run_ended_with(self) -> None:
        """Every terminal reason: only COMPLETED exits 0 and is ok."""
        for reason in TerminalReason:
            with self.subTest(reason=reason.name):
                code = invoke(["wait", ID], Book(wait=FakeWait([ended(reason)]))).code
                completed = reason is TerminalReason.COMPLETED
                self.assertEqual(code == 0, completed, msg="only a completed run exits 0")
                self.check_ok(
                    ["wait", ID], Book(wait=FakeWait([ended(reason)])), code, ok=completed
                )

    def test_a_report_of_a_failed_run_exits_zero_and_is_not_ok(self) -> None:
        """The one case where a zero exit goes with `ok` false."""
        for reason in TerminalReason:
            with self.subTest(reason=reason.name):
                text = report_text(make_report(reason))
                book = Book(report=FakeReport(result=ReportResult(report_json=text, pending=None)))
                completed = reason is TerminalReason.COMPLETED
                self.check_ok(["report", ID], book, 0, ok=completed)

    def test_an_unfinished_answer_is_ok(self) -> None:
        """PENDING is not a problem."""
        book = Book(wait=FakeWait([PENDING]))
        document = self.check_ok(["wait", ID, "--timeout-s", "0.001"], book, 3, ok=True)
        self.assertEqual(document["result"]["success"]["completion"], "PENDING", msg="renamed")
        pending = ReportResult(report_json=None, pending=make_status())
        self.check_ok(["report", ID], Book(report=FakeReport(result=pending)), 3, ok=True)

    def test_a_finished_run_without_a_reason_is_warned_about(self) -> None:
        """The line on stderr is now also in the reply."""
        status = WaitResult(ready=True, status=make_status())
        document = self.check_ok(["wait", ID], Book(wait=FakeWait([status])), 1, ok=False)
        codes = [warning["code"] for warning in document["warnings"]]
        self.assertEqual(codes, ["RUN_WITHOUT_REASON"], msg="said in the reply")

    def test_a_resolution_with_a_follow_up_problem_is_not_ok_and_says_why(self) -> None:
        """It took effect, so the case is success; something is not clean."""
        document = self.check_ok(
            ["quarantine", "resolve", ID], resolved("sandbox kept"), 1, ok=False
        )
        expected = [{"code": "QUARANTINE_FOLLOW_UP", "message": "sandbox kept"}]
        self.assertEqual(document["warnings"], expected, msg="an envelope warning")
        self.assertNotIn("warnings", document["result"]["success"], msg="not in the answer")

    def test_a_run_that_stays_held_exits_three_and_is_ok_with_its_notes(self) -> None:
        """PENDING is not a problem, whatever was noted on the way."""
        for outcome in (ResolutionOutcome.STILL_QUARANTINED, ResolutionOutcome.STILL_UNVERIFIED):
            with self.subTest(outcome=outcome.name):
                result = Resolution(
                    RUN_ID, outcome, warnings=(Notice(QUARANTINE_FOLLOW_UP, "still there"),)
                )
                book = Book(quarantine=FakeQuarantine(result=result))
                document = self.check_ok(["quarantine", "resolve", ID], book, 3, ok=True)
                self.assertEqual(len(document["warnings"]), 1, msg="the note is told")

    def test_a_log_answer_that_left_something_out_says_so(self) -> None:
        """Damaged lines, lines of another version and notes are one warning; a whole log, none."""
        _, whole = document_of(["log"], Book())
        self.assertEqual(whole["warnings"], [], msg="nothing left out")
        book = Book()
        book.log_reading.answer = replace(book.log_reading.answer, notes=("a note",))
        document = self.check_ok(["log"], book, 0, ok=True)
        codes = [warning["code"] for warning in document["warnings"]]
        self.assertEqual(codes, ["LOG_INCOMPLETE"], msg="told once")

    def test_the_text_form_is_the_answer_with_its_warnings_and_no_frame(self) -> None:
        """A person reads the result, not the envelope."""
        outcome = invoke(["quarantine", "resolve", ID, "--format", "text"], resolved("kept"))
        self.assertIn("QUARANTINE_FOLLOW_UP: kept", outcome.stdout, msg="the warning is shown")
        self.assertNotIn("schema_version", outcome.stdout, msg="no frame")


def printed_without_checks(argv: list[str], book: Book) -> tuple[int, dict[str, Any]]:
    """Run a command whose answer no schema accepts, as a damaged stored report is."""
    stdout = io.StringIO()
    code = main(
        argv,
        stdout,
        io.StringIO(),
        FixedVersion(),
        book.services,
        book.scope,
        warnings=ThreadWarnings(),
        attention=NoAttention(),
    )
    return code, json.loads(stdout.getvalue())


class DamagedReportTests(unittest.TestCase):
    """`ok` never comes from a name in the report when the reason is known or unreadable."""

    def test_a_followed_run_takes_ok_from_the_reason_that_gives_its_exit_code(self) -> None:
        """The store says FAILED; the report says nothing, or says otherwise."""
        whole = make_report(TerminalReason.FAILED).as_dict()
        silent = {key: value for key, value in whole.items() if key != "terminal_reason"}
        for name, report in (
            ("whole", whole),
            ("no reason", silent),
            ("another reason", whole | {"terminal_reason": "COMPLETED"}),
        ):
            with self.subTest(name):
                stored = ReportResult(report_json=json.dumps(report), pending=None)
                book = Book(
                    wait=FakeWait([ended(TerminalReason.FAILED)]),
                    report=FakeReport(result=stored),
                )
                code, document = printed_without_checks(["run", *SUBMIT], book)
                self.assertNotEqual(code, 0, msg="a failed run")
                self.assertFalse(document["ok"], msg="and not ok")

    def test_a_report_without_a_readable_reason_is_never_ok(self) -> None:
        """Absent, unknown and not a string."""
        whole = make_report(TerminalReason.COMPLETED).as_dict()
        silent = {key: value for key, value in whole.items() if key != "terminal_reason"}
        for name, report in (
            ("absent", silent),
            ("unknown", whole | {"terminal_reason": "DONE"}),
            ("not a string", whole | {"terminal_reason": ["COMPLETED"]}),
        ):
            with self.subTest(name):
                stored = ReportResult(report_json=json.dumps(report), pending=None)
                book = Book(report=FakeReport(result=stored))
                code, document = printed_without_checks(["report", ID], book)
                self.assertEqual(code, 0, msg="the question was answered")
                self.assertFalse(document["ok"], msg="and the run is not known to have completed")


class OkAgainstExitCodeTests(unittest.TestCase):
    """Every command against the rule: `ok` is false whenever the exit code is not 0 or 3."""

    def test_no_command_says_ok_with_a_failing_exit_code_or_the_reverse(self) -> None:
        """Success, a failure to build the services, and every end of a run."""
        books: list[tuple[str, Callable[[], Book]]] = [
            ("success", resolved),
            ("broken", lambda: Book(factory_error=RunStoreError("no store"),
                                    admin_factory_error=RunStoreError("no settings"),
                                    listing_factory_error=RunStoreError("no store"))),
            ("follow-up", lambda: resolved("kept")),
        ]  # fmt: skip
        books.extend((reason.name, partial(book_ending, reason)) for reason in TerminalReason)
        for _, argv, _ in COMMANDS:
            for name, build in books:
                with self.subTest(argv=argv, book=name):
                    code, document = document_of(argv, build())
                    failed_report = argv[0] == "report" and name in {
                        reason.name for reason in TerminalReason if reason.name != "COMPLETED"
                    }
                    expected = code in {0, 3} and not failed_report
                    self.assertEqual(document["ok"], expected, msg=f"exit code {code}")


def book_ending(reason: TerminalReason) -> Book:
    """Build a book whose run ended with `reason`, with the matching report."""
    text = report_text(make_report(reason))
    return Book(
        wait=FakeWait([ended(reason)]),
        report=FakeReport(result=ReportResult(report_json=text, pending=None)),
    )


if __name__ == "__main__":
    unittest.main()
