"""The command line and the MCP tool endpoint name the same failure by the same code.

Owner decision 2026-11-22: a failure prints the MCP failure object. The failures a use case raises
carry the same code and message in both entry points; the refusals of malformed arguments carry
the same code and each row says whether the message differs.
"""

import io
import json
import unittest

from agents_dispatcher.adapters.system.thread_warnings import ThreadWarnings
from agents_dispatcher.application.errors import NoProviderEligibleError
from agents_dispatcher.application.tool_schemas import INVALID_ARGUMENT
from agents_dispatcher.domain.routing import Rejected
from agents_dispatcher.interfaces.cli.app import main
from tests.support.cli_book import Book, FakeStart, FakeStatus, FakeStop, FixedVersion
from tests.support.cli_failure import failure_of
from tests.support.quiet import NoAttention
from tests.support.reply import error_of
from tests.support.routing import REFUSED
from tests.support.run_spies import RUN_ID
from tests.unit.test_cli_failure_object import RAISED
from tests.unit.test_cli_start_after_accept import book_over
from tests.unit.test_start_failure_after_accept import SITES
from tests.unit.test_tool_endpoint import make_endpoint, never

ID = RUN_ID.value


def cli_failure(argv: list[str], book: Book) -> tuple[int, dict[str, str]]:
    """Run the command and return its exit code and the failure object it printed."""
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
    return code, failure_of(stdout.getvalue())


def tool_failure(name: str, arguments: dict[str, object], book: Book) -> dict[str, object]:
    """Call the tool and return the `error` object of its payload."""
    outcome = make_endpoint(book).call(name, arguments, never)
    return error_of(outcome.payload)


class RaisedParityTests(unittest.TestCase):
    """A failure a use case raises is the same object in both entry points."""

    def test_every_raised_failure_has_the_same_code_and_message_in_both(self) -> None:
        """Both read the one failure table, so neither can drift from the other."""
        for error in RAISED:
            with self.subTest(error=type(error).__name__):
                _, printed = cli_failure(["status", ID], Book(status=FakeStatus(error=error)))
                carried = tool_failure(
                    "status", {"run_id": ID}, Book(status=FakeStatus(error=error))
                )
                self.assertEqual(printed, carried, msg="the command line prints what MCP carries")


class RejectionParityTests(unittest.TestCase):
    """A rejection is the same document in both entry points."""

    def test_a_rejection_prints_what_the_start_tool_carries(self) -> None:
        """The failure object and the evaluated links beside it, member for member."""
        error = NoProviderEligibleError(Rejected((REFUSED,), task_type="audit"))
        stdout, stderr = io.StringIO(), io.StringIO()
        book = Book(start=FakeStart(error=error))
        code = main(
            ["start", "--provider", "codex", "--repo", "r", "--task", "t"],
            stdout,
            stderr,
            FixedVersion(),
            book.services,
            book.scope,
            warnings=ThreadWarnings(),
            attention=NoAttention(),
        )
        arguments = {"provider": "codex", "repo": "r", "task": "t"}
        outcome = make_endpoint(Book(start=FakeStart(error=error))).call("start", arguments, never)
        self.assertEqual(code, 20, msg="a rejected submission exits 20")
        self.assertEqual(json.loads(stdout.getvalue()), outcome.payload, msg="the same document")


class StartAfterAcceptParityTests(unittest.TestCase):
    """A start that fails after storing its run is the same document in both entry points.

    A `ValueError` is the one exception and is not among the sites: the tools have always called
    it an invalid argument and the command line a failure. Both name the run.
    """

    def test_every_site_prints_what_the_tool_carries(self) -> None:
        """`start` beside the start tool, `run` (no provider) beside the route tool."""
        task = ["--repo", "/work/example", "--task", "t"]
        given: dict[str, object] = {"repo": "/work/example", "task": "t"}
        pairs: tuple[tuple[list[str], str, dict[str, object]], ...] = (
            (["start", "--provider", "codex", *task], "start", {**given, "provider": "codex"}),
            (["run", *task], "route", given),
        )
        for argv, tool, arguments in pairs:
            for site in SITES:
                with self.subTest(command=argv[0], site=site.name):
                    stdout, book = io.StringIO(), book_over(site.build())
                    main(
                        argv,
                        stdout,
                        io.StringIO(),
                        FixedVersion(),
                        book.services,
                        book.scope,
                        warnings=ThreadWarnings(),
                        attention=NoAttention(),
                    )
                    endpoint = make_endpoint(book_over(site.build()))
                    carried = endpoint.call(tool, arguments, never).payload
                    self.assertIn("run_id", error_of(carried), msg="the tool names the run")
                    printed = json.loads(stdout.getvalue())
                    self.assertEqual(printed["operation"], argv[0], msg="the command performed")
                    self.assertEqual(
                        printed | {"operation": tool}, carried, msg="else the same document"
                    )


class ArgumentParityTests(unittest.TestCase):
    """Malformed arguments: one code, the message is worded by each entry point."""

    def test_a_bad_run_id_has_one_code_and_two_wordings(self) -> None:
        """The command line names the argument; the tool names the schema pattern."""
        code, printed = cli_failure(["status", "zzz"], Book())
        carried = tool_failure("status", {"run_id": "zzz"}, Book())
        self.assertEqual(code, 2, msg="invalid input")
        self.assertEqual(printed["code"], INVALID_ARGUMENT, msg="the command line's code")
        self.assertEqual(carried["code"], INVALID_ARGUMENT, msg="the tool's code")
        self.assertNotEqual(printed["message"], carried["message"], msg="the wording differs")

    def test_a_zero_timeout_has_one_code_and_two_wordings(self) -> None:
        """The command line names the option; the tool names the field."""
        code, printed = cli_failure(["wait", ID, "--timeout-s", "0"], Book())
        carried = tool_failure("wait", {"run_id": ID, "timeout_s": 0}, Book())
        self.assertEqual(code, 2, msg="invalid input")
        self.assertEqual(printed["code"], INVALID_ARGUMENT, msg="the command line's code")
        self.assertEqual(carried["code"], INVALID_ARGUMENT, msg="the tool's code")
        self.assertNotEqual(printed["message"], carried["message"], msg="the wording differs")

    def test_a_stop_reason_the_use_case_refuses_has_one_code_and_one_message(self) -> None:
        """A `ValueError` of the use case is worded once, so both print the same message."""
        error = ValueError("reason must not be blank")
        code, printed = cli_failure(["stop", ID, "--reason", "x"], Book(stop=FakeStop(error=error)))
        carried = tool_failure(
            "stop", {"run_id": ID, "reason": "x"}, Book(stop=FakeStop(error=error))
        )
        self.assertEqual(code, 2, msg="invalid input")
        self.assertEqual(printed, carried, msg="the same code and the same message")


if __name__ == "__main__":
    unittest.main()
