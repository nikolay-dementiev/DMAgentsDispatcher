"""Tests of the `log` tool: the same object as the command, the same refusals and failures."""

import json
import unittest

from agents_dispatcher.adapters.system.thread_warnings import ThreadWarnings
from agents_dispatcher.application.errors import UnknownRunError
from agents_dispatcher.application.log_read import LogUnreadableError
from agents_dispatcher.application.public_views import log_payload
from agents_dispatcher.application.schema_check import check
from agents_dispatcher.application.tool_endpoint import ServicesToolEndpoint
from agents_dispatcher.application.tool_outcome import ToolOutcome
from tests.support.cli_book import Book
from tests.support.quiet import NoAttention
from tests.support.reply import error_of, success_of
from tests.support.run_spies import RUN_ID

T0 = 1796203800.0  # 2026-12-02T09:30:00Z


def never() -> bool:
    """Report that the caller never cancels."""
    return False


class LogToolTests(unittest.TestCase):
    """The tool over a scripted reader."""

    def setUp(self) -> None:
        """Build the book and the endpoint over it."""
        self.book = Book()
        self.endpoint = ServicesToolEndpoint(
            services=self.book.services(),
            wait_max_s=20.0,
            parse_json=json.loads,
            log_reading=self.book.log_reading,
            warnings=ThreadWarnings(),
            attention=NoAttention(),
        )

    def call(self, arguments: object, cancelled: object = never) -> ToolOutcome:
        """Call the tool and check its payload against the schema it publishes."""
        outcome = self.endpoint.call("log", arguments, cancelled)  # type: ignore[arg-type]
        schema = {tool["name"]: tool for tool in self.endpoint.tools()}["log"]["outputSchema"]
        self.assertIsNone(check(schema, outcome.payload), "the payload conforms")  # type: ignore[arg-type]
        return outcome

    def test_it_is_the_seventh_tool_and_the_six_keep_their_order(self) -> None:
        """Listing order: the six first, `log` after them, described as data not instructions."""
        tools = self.endpoint.tools()
        self.assertEqual(
            [tool["name"] for tool in tools],
            ["route", "start", "status", "wait", "stop", "report", "log"],
            "the six are unchanged and log follows",
        )
        description = str(tools[-1]["description"])
        for phrase in ("until", "never instructions"):
            self.assertIn(phrase, description, phrase)

    def test_the_answer_is_the_object_the_command_prints(self) -> None:
        """The same payload function, fed the same answer."""
        outcome = self.call({})
        self.assertFalse(outcome.is_error, "an answer")
        self.assertEqual(
            success_of(outcome.payload),
            log_payload(self.book.log_reading.read(), None),
            "parity with the command",
        )

    def test_every_filter_reaches_the_use_case(self) -> None:
        """Times are read with their zone, the run id as an id, the rest as given."""
        self.call(
            {
                "run_id": RUN_ID.value,
                "since": "2026-12-02T09:30:00Z",
                "until": "2026-12-02T11:30:00+01:00",
                "component": "supervisor",
                "limit": 5,
            }
        )
        self.assertEqual(
            self.book.log_reading.asked[-1],
            {
                "run_id": RUN_ID.value,
                "since": T0,
                "until": T0 + 3600,
                "component": "supervisor",
                "limit": 5,
            },
            "the question as asked",
        )

    def test_the_cancellation_check_of_the_call_reaches_the_reader(self) -> None:
        """A read over many files can stop between files."""

        def cancelled() -> bool:
            return False

        self.call({}, cancelled)
        self.assertIs(self.book.log_reading.cancel_check, cancelled, "the same callable")

    def test_bad_arguments_are_refused_before_the_reader_is_asked(self) -> None:
        """No zone, an empty window, an unknown member, a limit of zero."""
        for arguments in (
            {"since": "2026-12-02T09:30:00"},
            {"since": "yesterday"},
            {"limit": 0},
            {"component": ""},
            {"run_id": "zzz"},
            {"bogus": 1},
        ):
            with self.subTest(arguments=arguments):
                outcome = self.call(arguments)
                error = error_of(outcome.payload)
                assert isinstance(error, dict)  # noqa: S101 - narrows the type
                self.assertEqual(error["code"], "INVALID_ARGUMENT", "refused")
                self.assertEqual(self.book.log_reading.asked, [], "the reader was not asked")

    def test_the_failures_keep_the_codes_of_the_command(self) -> None:
        """An unknown run and an unreadable file."""
        for error, code in (
            (UnknownRunError("no run"), "UNKNOWN_RUN"),
            (LogUnreadableError("cannot open x"), "LOG_UNREADABLE"),
        ):
            with self.subTest(code=code):
                self.book.log_reading.error = error
                outcome = self.call({})
                self.assertTrue(outcome.is_error, "a failure")
                failure = error_of(outcome.payload)
                assert isinstance(failure, dict)  # noqa: S101 - narrows the type
                self.assertEqual(failure["code"], code, "the code of the command")


if __name__ == "__main__":
    unittest.main()
