"""A warning of a call reaches the reply of that call and of no other."""

import io
import json
import threading
import unittest
from collections.abc import Callable

from agents_dispatcher.adapters.system.thread_warnings import ThreadWarnings
from agents_dispatcher.application.call_warnings import STORE_LEFTOVER, told_and_kept
from agents_dispatcher.application.public_views import quarantine_answer
from agents_dispatcher.application.quarantine_resolution import Resolution, ResolutionOutcome
from agents_dispatcher.application.reply import Notice
from agents_dispatcher.application.tool_endpoint import ServicesToolEndpoint
from agents_dispatcher.interfaces.cli.app import main
from tests.support.cli_book import Book, FakeStatus, FixedVersion
from tests.support.quiet import NoAttention
from tests.support.run_spies import RUN_ID

ID = RUN_ID.value
BOUND_S = 10.0


class WarningStatus(FakeStatus):
    """A status read that warns with a text of its own while it runs."""

    def __init__(self, warn: Callable[[], None]) -> None:
        """Keep what to do during the read."""
        super().__init__()
        self._warn = warn

    def status(self, run_id: object) -> object:  # type: ignore[override]
        """Warn, then answer."""
        self._warn()
        return super().status(run_id)  # type: ignore[arg-type]


class ThreadWarningsTests(unittest.TestCase):
    """The collector of one call per thread."""

    def test_what_is_added_after_begin_is_taken_in_order(self) -> None:
        """A second begin starts empty."""
        warnings = ThreadWarnings()
        warnings.add("EARLY", "before any call")
        warnings.begin()
        warnings.add("A", "one")
        warnings.add("B", "two")
        self.assertEqual(warnings.taken(), (Notice("A", "one"), Notice("B", "two")), msg="kept")
        warnings.begin()
        self.assertEqual(warnings.taken(), (), msg="a new call")


class CommandWarningTests(unittest.TestCase):
    """A command prints what was warned while it ran."""

    def test_a_warning_is_in_the_envelope_and_does_not_make_it_not_ok(self) -> None:
        """The exit code is unchanged."""
        warnings = ThreadWarnings()
        book = Book(status=WarningStatus(lambda: warnings.add(STORE_LEFTOVER, "left")))
        stdout = io.StringIO()
        code = main(
            ["status", ID],
            stdout,
            io.StringIO(),
            FixedVersion(),
            book.services,
            book.scope,
            warnings=warnings,
            attention=NoAttention(),
        )
        document = json.loads(stdout.getvalue())
        self.assertEqual(code, 0, msg="unchanged")
        self.assertTrue(document["ok"], msg="nothing is unclean")
        expected = [{"code": STORE_LEFTOVER, "message": "left"}]
        self.assertEqual(document["warnings"], expected, msg="told")


class ToolWarningTests(unittest.TestCase):
    """Tool calls run side by side; each gets its own warnings."""

    def test_two_calls_at_once_do_not_share_warnings(self) -> None:
        """Both warn before either answers."""
        warnings = ThreadWarnings()
        both = threading.Barrier(2, timeout=BOUND_S)

        def warn() -> None:
            warnings.add("MINE", threading.current_thread().name)
            both.wait()

        book = Book(status=WarningStatus(warn))
        endpoint = ServicesToolEndpoint(
            services=book.services(),
            wait_max_s=20.0,
            parse_json=json.loads,
            log_reading=book.log_reading,
            warnings=warnings,
            attention=NoAttention(),
        )
        answers: dict[str, object] = {}

        def call() -> None:
            outcome = endpoint.call("status", {"run_id": ID}, lambda: False)
            answers[threading.current_thread().name] = outcome.payload["warnings"]

        threads = [threading.Thread(target=call, name=name) for name in ("first", "second")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(BOUND_S)
        expected = {name: [{"code": "MINE", "message": name}] for name in ("first", "second")}
        self.assertEqual(answers, expected, msg="each call its own")


class BoundedWarningTests(unittest.TestCase):
    """A reply stays small whatever went wrong beside the call."""

    def taken(self, warnings: ThreadWarnings) -> list[tuple[str, str]]:
        """Return codes and messages."""
        return [(notice.code, notice.message) for notice in warnings.taken()]

    def test_a_flood_of_one_code_is_cut_and_counted_and_others_stay(self) -> None:
        """Twenty of a code are told; the rest are counted."""
        warnings = ThreadWarnings()
        warnings.begin()
        for number in range(500):
            warnings.add("SWEEP_PROBLEM", f"run {number}")
        warnings.add("QUOTA", "of the selected link")
        told = self.taken(warnings)
        self.assertEqual(len(told), 22, msg="twenty, the other code, the count")
        self.assertEqual(told[0], ("SWEEP_PROBLEM", "run 0"), msg="in order")
        self.assertIn(("QUOTA", "of the selected link"), told, msg="not crowded out")
        left = "480 more SWEEP_PROBLEM warnings are left out; standard error has them all"
        self.assertEqual(told[-1], ("WARNINGS_TRUNCATED", left), msg="counted")

    def test_a_long_message_is_cut(self) -> None:
        """One message cannot fill a reply."""
        warnings = ThreadWarnings()
        warnings.begin()
        warnings.add("LONG", "x" * 5_000)
        self.assertLessEqual(len(warnings.taken()[0].message.encode()), 1024, msg="bounded")

    def test_the_notes_of_a_resolution_are_bounded_too(self) -> None:
        """A resolution can carry one note for each process it could not read."""
        notes = tuple(Notice("QUARANTINE_FOLLOW_UP", "y" * 3_000) for _ in range(50))
        resolution = Resolution(RUN_ID, ResolutionOutcome.SETTLED, warnings=notes)
        told = quarantine_answer(resolution).warnings
        self.assertEqual(len(told), 21, msg="twenty and the count")
        self.assertEqual(
            told[-1].message,
            "30 more QUARANTINE_FOLLOW_UP warnings are left out; standard error has them all",
            msg="count",
        )
        self.assertLessEqual(len(told[0].message.encode()), 1024, msg="each bounded")

    def test_a_warning_is_kept_even_when_standard_error_is_gone(self) -> None:
        """The reply is the other place a warning is told."""
        warnings = ThreadWarnings()
        warnings.begin()

        def gone(message: str) -> None:
            raise OSError(message)

        with self.assertRaises(OSError, msg="the writer's failure still shows"):
            told_and_kept(warnings, STORE_LEFTOVER, gone)("left")
        self.assertEqual(warnings.taken(), (Notice(STORE_LEFTOVER, "left"),), msg="kept")


if __name__ == "__main__":
    unittest.main()
