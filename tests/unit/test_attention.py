"""`attention` names what waits for a person, and a reading that fails never costs the answer."""

import io
import json
import signal
import sqlite3
import time
import unittest
from contextlib import closing
from pathlib import Path

from agents_dispatcher.adapters.system.sqlite_held_runs import SqliteHeldRuns
from agents_dispatcher.adapters.system.thread_warnings import ThreadWarnings
from agents_dispatcher.application.attention import (
    ATTENTION_TRUNCATED,
    ATTENTION_UNAVAILABLE,
    HeldRuns,
    ReadAttention,
)
from agents_dispatcher.application.errors import RunStoreError
from agents_dispatcher.application.reply import AttentionItem, Notice
from agents_dispatcher.application.tool_endpoint import ServicesToolEndpoint
from agents_dispatcher.domain.run import RunId
from agents_dispatcher.domain.views import StatusView
from agents_dispatcher.interfaces.cli.app import main
from tests.support.cli_book import Book, FakeStatus, FixedVersion
from tests.support.run_spies import RUN_ID
from tests.unit.test_run_store_quarantine import QuarantineStoreCase, accepted

ID = RUN_ID.value
OTHER = "22222222-2222-4222-8222-222222222222"
THIRD = "33333333-3333-4333-8333-333333333333"
ITEM = {
    "id": f"quarantine:{OTHER}",
    "code": "RUN_QUARANTINED",
    "message": f"run {OTHER} is held in quarantine",
    "remedy": f"agentsd quarantine resolve {OTHER}",
}


class Held:
    """Held runs a test chooses; `failure` is raised, `signal_number` is sent while reading."""

    def __init__(
        self,
        *ids: str,
        total: int | None = None,
        failure: BaseException | None = None,
        signal_number: int | None = None,
    ) -> None:
        """Keep what to answer."""
        self.ids = ids
        self.total = len(ids) if total is None else total
        self.failure = failure
        self.signal_number = signal_number
        self.asked: list[int] = []

    def held(self, limit: int) -> tuple[tuple[RunId, ...], int]:
        """Answer, fail or be interrupted."""
        self.asked.append(limit)
        if self.signal_number is not None:
            signal.raise_signal(self.signal_number)
        if self.failure is not None:
            raise self.failure
        return tuple(RunId(value) for value in self.ids[:limit]), self.total


def reading(source: HeldRuns, limit: int = 20) -> ReadAttention:
    """Return the reader over a source that is there."""
    return ReadAttention(lambda: (source, limit))


class JournalStatus(FakeStatus):
    """A status read that writes down that it ran."""

    def __init__(self, journal: list[str]) -> None:
        """Keep the journal."""
        super().__init__()
        self._journal = journal

    def status(self, run_id: RunId) -> StatusView:
        """Write it down, then answer."""
        self._journal.append("operation")
        return super().status(run_id)


class JournalHeld(Held):
    """Held runs that write down that they were read."""

    def __init__(self, journal: list[str]) -> None:
        """Keep the journal."""
        super().__init__()
        self._journal = journal

    def held(self, limit: int) -> tuple[tuple[RunId, ...], int]:
        """Write it down, then answer."""
        self._journal.append("attention")
        return super().held(limit)


class ReadAttentionTests(unittest.TestCase):
    """What the reader makes of the held runs."""

    def test_nothing_held_is_an_empty_list_and_a_held_run_is_one_item(self) -> None:
        """The item names the command that settles it."""
        self.assertEqual(reading(Held()).read(), ((), ()), msg="looked at, nothing")
        items, notices = reading(Held(OTHER)).read()
        self.assertEqual(items, (AttentionItem(**ITEM),), msg="the item")
        self.assertEqual(notices, (), msg="nothing else to say")

    def test_more_than_the_limit_is_told_with_the_total(self) -> None:
        """A cut list never looks whole."""
        source = Held(OTHER, THIRD, total=7)
        items, notices = reading(source, limit=1).read()
        self.assertEqual(source.asked, [1], msg="only the limit is read")
        self.assertEqual(len(items or ()), 1, msg="cut")
        expected = Notice(ATTENTION_TRUNCATED, "1 of 7 items are shown")
        self.assertEqual(notices, (expected,), msg="the total")

    def test_a_reading_that_fails_is_none_and_a_warning_whatever_failed(self) -> None:
        """Not looked at is not the same as nothing."""
        for failure in (RunStoreError("locked"), RuntimeError("unexpected"), KeyboardInterrupt()):
            with self.subTest(failure=type(failure).__name__):
                items, notices = reading(Held(failure=failure)).read()
                self.assertIsNone(items, msg="not looked at")
                self.assertEqual([n.code for n in notices], [ATTENTION_UNAVAILABLE], msg="said")

    def test_broken_settings_are_a_warning_too(self) -> None:
        """The source is built at the time of the reading."""

        def build() -> tuple[HeldRuns, int]:
            message = "settings are broken"
            raise ValueError(message)

        items, notices = ReadAttention(build).read()
        self.assertIsNone(items, msg="not looked at")
        self.assertIn("settings are broken", notices[0].message, msg="why")


class SqliteHeldRunsTests(QuarantineStoreCase):
    """The held runs read from the store file, without writing it."""

    def held(self, limit: int = 20, busy_s: float = 2.0) -> tuple[list[str], int]:
        """Read the store."""
        ids, total = SqliteHeldRuns(self.path, busy_s=busy_s).held(limit)
        return [run_id.value for run_id in ids], total

    def test_no_store_file_holds_nothing_and_is_not_created(self) -> None:
        """A reading creates no state."""
        self.assertEqual(self.held(), ([], 0), msg="nothing")
        self.assertFalse(Path(self.path).parent.exists(), msg="not created")

    def test_only_quarantined_runs_the_oldest_first_and_counted_past_the_limit(self) -> None:
        """A running run is not waiting for a person."""
        store = self.make_store()
        self.quarantined(store)
        for value in (OTHER, THIRD):
            store.accept(accepted(RunId(value)))
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute(
                "UPDATE runs SET state = 'QUARANTINED', started_at = 1 WHERE run_id = ?", (THIRD,)
            )
        self.assertEqual(self.held(), ([THIRD, ID], 2), msg="oldest first, not the running one")
        self.assertEqual(self.held(limit=1), ([THIRD], 2), msg="the total is of all")

    def test_a_store_a_writer_holds_fails_within_the_wait(self) -> None:
        """The reading has its own short wait."""
        self.quarantined(self.make_store())
        with closing(sqlite3.connect(self.path, isolation_level=None)) as writer:
            writer.execute("BEGIN EXCLUSIVE")
            began = time.monotonic()
            with self.assertRaises(RunStoreError, msg="locked"):
                self.held(busy_s=0.1)
            self.assertLess(time.monotonic() - began, 1.5, msg="not the store's wait")
            writer.execute("ROLLBACK")

    def test_a_damaged_file_is_a_store_error(self) -> None:
        """Not a database."""
        Path(self.path).parent.mkdir(parents=True)
        Path(self.path).write_bytes(b"not a database" * 100)
        with self.assertRaises(RunStoreError, msg="damaged"):
            self.held()


class FrontEndAttentionTests(unittest.TestCase):
    """Both front ends put the reading into the reply and let it change nothing else."""

    def command(self, source: HeldRuns, *argv: str) -> tuple[int, str]:
        """Run a command with the reader."""
        book = Book()
        stdout = io.StringIO()
        code = main(
            list(argv),
            stdout,
            io.StringIO(),
            FixedVersion(),
            book.services,
            book.scope,
            attention=reading(source),
            warnings=ThreadWarnings(),
        )
        return code, stdout.getvalue()

    def test_a_command_lists_what_is_held_and_stays_ok(self) -> None:
        """The item does not change `ok` or the exit code."""
        code, text = self.command(Held(OTHER), "status", ID)
        document = json.loads(text)
        self.assertEqual(code, 0, msg="unchanged")
        self.assertTrue(document["ok"], msg="unchanged")
        self.assertEqual(document["attention"], [ITEM], msg="listed")

    def test_a_started_run_keeps_its_id_when_the_reading_is_interrupted_or_fails(self) -> None:
        """A signal arrives while the store is read, or the reading breaks."""
        # A suite started as a background job may ignore SIGINT; the case needs Python's handler.
        previous = signal.signal(signal.SIGINT, signal.default_int_handler)
        self.addCleanup(signal.signal, signal.SIGINT, previous)
        sources = {
            "signal": Held(signal_number=signal.SIGINT),
            "locked": Held(failure=RunStoreError("database is locked")),
            "unexpected": Held(failure=RuntimeError("unexpected")),
        }
        for name, source in sources.items():
            with self.subTest(name):
                code, text = self.command(
                    source, "start", "--provider", "openai", "--repo", "r", "--task", "t"
                )
                document = json.loads(text)
                self.assertEqual(code, 0, msg="unchanged")
                self.assertEqual(document["result"]["success"]["run_id"], ID, msg="kept")
                self.assertIsNone(document["attention"], msg="not looked at")
                codes = [warning["code"] for warning in document["warnings"]]
                self.assertEqual(codes, [ATTENTION_UNAVAILABLE], msg="said")

    def test_the_text_view_shows_each_item_with_its_remedy(self) -> None:
        """A person sees what waits."""
        _, text = self.command(Held(OTHER), "status", ID, "--format", "text")
        line = f"attention RUN_QUARANTINED: {ITEM['message']} ({ITEM['remedy']})\n"
        self.assertIn(line, text, msg="shown")

    def test_a_tool_call_lists_what_is_held(self) -> None:
        """The same member on the MCP side."""
        book = Book()
        endpoint = ServicesToolEndpoint(
            services=book.services(),
            wait_max_s=1.0,
            parse_json=json.loads,
            log_reading=book.log_reading,
            attention=reading(Held(OTHER)),
            warnings=ThreadWarnings(),
        )
        outcome = endpoint.call("status", {"run_id": ID}, lambda: False)
        self.assertEqual(outcome.payload["attention"], [ITEM], msg="listed")
        self.assertTrue(outcome.payload["ok"], msg="unchanged")
        unknown = endpoint.call("nonsense", {}, lambda: False)
        self.assertIsNone(unknown.payload["attention"], msg="not looked at")

    def test_a_tool_call_reads_after_its_operation(self) -> None:
        """What the call itself settles or holds is told as it is now."""
        journal: list[str] = []
        book = Book(status=JournalStatus(journal))
        endpoint = ServicesToolEndpoint(
            services=book.services(),
            wait_max_s=1.0,
            parse_json=json.loads,
            log_reading=book.log_reading,
            warnings=ThreadWarnings(),
            attention=reading(JournalHeld(journal)),
        )
        endpoint.call("status", {"run_id": ID}, lambda: False)
        self.assertEqual(journal, ["operation", "attention"], msg="in this order")


if __name__ == "__main__":
    unittest.main()
