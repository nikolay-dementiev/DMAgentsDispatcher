"""Every command answers with the envelope, and `ok` follows what happened."""

import json
import unittest
from typing import Any

from agents_dispatcher.application.quarantine_resolution import Resolution, ResolutionOutcome
from agents_dispatcher.application.run_queries import ReportResult, WaitResult
from agents_dispatcher.domain.run import TerminalReason
from agents_dispatcher.interfaces.cli.catalogue import CATALOGUE
from tests.support.cli_book import (
    PENDING,
    Book,
    FakeQuarantine,
    FakeReport,
    FakeWait,
    ended,
    invoke,
    make_report,
    make_status,
    report_text,
)
from tests.support.run_spies import RUN_ID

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
    (("quarantine", "resolve"), ["quarantine", "resolve", ID], "quarantine.resolve"),
    (("config", "init"), ["config", "init"], "config.init"),
    (("config", "show"), ["config", "show"], "config.show"),
)


def resolved(*warnings: str) -> Book:
    """Build a book in which every command succeeds; a resolution settles with `warnings`."""
    result = Resolution(RUN_ID, ResolutionOutcome.SETTLED, warnings=warnings)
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
                result = Resolution(RUN_ID, outcome, warnings=("still there",))
                book = Book(quarantine=FakeQuarantine(result=result))
                document = self.check_ok(["quarantine", "resolve", ID], book, 3, ok=True)
                self.assertEqual(len(document["warnings"]), 1, msg="the note is told")

    def test_the_text_form_is_the_answer_with_its_warnings_and_no_frame(self) -> None:
        """A person reads the result, not the envelope."""
        outcome = invoke(["quarantine", "resolve", ID, "--format", "text"], resolved("kept"))
        self.assertIn("QUARANTINE_FOLLOW_UP: kept", outcome.stdout, msg="the warning is shown")
        self.assertNotIn("schema_version", outcome.stdout, msg="no frame")


if __name__ == "__main__":
    unittest.main()
