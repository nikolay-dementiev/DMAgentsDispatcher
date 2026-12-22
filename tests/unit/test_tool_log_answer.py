"""The `log` tool over real files: the answer fits the frame; `until` walks back, no gaps."""

import json
import tempfile
import unittest
from pathlib import Path

from agents_dispatcher.adapters.system.settings_loader import load_settings, shipped_defaults_text
from agents_dispatcher.adapters.system.thread_warnings import ThreadWarnings
from agents_dispatcher.adapters.system.work_log_reader import FileLogReader
from agents_dispatcher.application.attention import Attention, AttentionReader
from agents_dispatcher.application.call_warnings import CallWarnings
from agents_dispatcher.application.log_read import LogReading, ReadLog
from agents_dispatcher.application.reply import AttentionItem
from agents_dispatcher.application.schema_check import check
from agents_dispatcher.application.tool_endpoint import ServicesToolEndpoint
from agents_dispatcher.domain.run import RunId
from agents_dispatcher.interfaces.mcp.framing import encode_frame
from agents_dispatcher.interfaces.mcp.server import _result_for
from tests.support.cli_book import Book
from tests.support.quiet import NoAttention
from tests.support.reply import success_of

SETTINGS = load_settings(
    defaults_text=shipped_defaults_text(), user_text=None, account_home="/home/example"
)
DAY = "agentsd-2026-12-02.log"


def record(number: int, filler: str) -> str:
    """Return one synthetic record; `number` seconds after 09:00 UTC, `filler` as its data."""
    stamp = f"2026-12-02T{9 + number // 3600:02d}:{number // 60 % 60:02d}:{number % 60:02d}.000000Z"
    return json.dumps(
        {
            "v": 1,
            "time_utc": stamp,
            "time_local": stamp,
            "kind": "action",
            "level": "info",
            "author": {"component": "cli"},
            "action": f"a{number}",
            "exec": None,
            "result": None,
            "data": {"text": filler},
        }
    )


class NoRuns:
    """A run directory that is never asked: the files exist."""

    def knows(self, run_id: RunId) -> bool:
        """Know no run."""
        del run_id
        return False


class FullWarnings(ThreadWarnings):
    """Three flooded codes of long messages that double when escaped."""

    def begin(self) -> None:
        """Start the call already full."""
        super().begin()
        for code in ("STORE_LEFTOVER", "SWEEP_PROBLEM", "LOG_LINE_LOST"):
            for _ in range(30):
                self.add(code, '"\\' * 5000)


class FullAttention:
    """As many held runs as a reply lists."""

    def __init__(self, count: int = 20) -> None:
        """Keep how many items a reply lists."""
        self.count = count

    def read(self) -> Attention:
        """Return the items."""
        ids = (f"{number:08d}-0000-4000-8000-000000000000" for number in range(self.count))
        items = tuple(
            AttentionItem(f"quarantine:{i}", "RUN_QUARANTINED", f"run {i} is held", f"resolve {i}")
            for i in ids
        )
        return items, ()


def endpoint_over(
    reading: LogReading, warnings: CallWarnings, attention: AttentionReader
) -> ServicesToolEndpoint:
    """Return an endpoint whose `log` reads for real."""
    return ServicesToolEndpoint(
        services=Book().services(),
        wait_max_s=20.0,
        parse_json=json.loads,
        log_reading=reading,
        warnings=warnings,
        attention=attention,
    )


class LogToolOverFilesTests(unittest.TestCase):
    """The shipped bound with a real reader."""

    def setUp(self) -> None:
        """Make a log folder and the endpoint over a reader that uses the MCP byte bound."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name) / "logs"
        self.folder.mkdir()
        reading = ReadLog(
            source=FileLogReader(str(self.folder), str(Path(scratch.name) / "outbox")),
            runs=NoRuns(),
            default_items=SETTINGS.public_log_default_items,
            max_items=SETTINGS.public_log_max_items,
            answer_bytes=SETTINGS.mcp.log_answer_bytes,
        )
        self.reading = reading
        self.endpoint = endpoint_over(reading, ThreadWarnings(), NoAttention())

    def call(self, arguments: dict[str, object]) -> dict[str, object]:
        """Call the tool; the answer must conform to its schema."""
        outcome = self.endpoint.call("log", arguments, lambda: False)
        schema = {tool["name"]: tool for tool in self.endpoint.tools()}["log"]["outputSchema"]
        self.assertIsNone(check(schema, outcome.payload), "conforms")  # type: ignore[arg-type]
        return success_of(outcome.payload)

    def test_the_largest_answer_fits_the_frame_even_with_quotes_and_backslashes(self) -> None:
        """Escaping widens the text copy and the data copy; the bound leaves room for both."""
        filler = '"\\' * 900  # every character is escaped twice over in the frame
        (self.folder / DAY).write_text(
            "\n".join(record(number, filler) for number in range(1, 400)) + "\n", encoding="utf-8"
        )
        payload = self.call({"limit": 2000})
        records = payload["records"]
        assert isinstance(records, list)  # noqa: S101 - narrows the type
        self.assertLess(len(records), 399, "the byte bound left older records out")
        self.assertTrue(payload["truncated"], "and says so")
        self.assertTrue(payload["bytes_bound_hit"], "and names the bound")
        frame = encode_frame(
            _result_for(1, self.endpoint.call("log", {"limit": 2000}, lambda: False))
        )
        self.assertLessEqual(len(frame), SETTINGS.mcp.frame_out_bytes, "it fits the frame")

    def test_the_largest_answer_still_fits_with_full_warnings_and_attention(self) -> None:
        """What a reply carries beside the result takes its room in the same frame."""
        filler = '"\\' * 900
        (self.folder / DAY).write_text(
            "\n".join(record(number, filler) for number in range(1, 400)) + "\n", encoding="utf-8"
        )
        self.endpoint = endpoint_over(self.reading, FullWarnings(), FullAttention())
        outcome = self.endpoint.call("log", {"limit": 2000}, lambda: False)
        self.assertEqual(len(outcome.payload["attention"]), 20, "a full list")  # type: ignore[arg-type]
        self.assertGreater(len(outcome.payload["warnings"]), 60, "full warnings")  # type: ignore[arg-type]
        frame = encode_frame(_result_for(1, outcome))
        floor = 12 * SETTINGS.mcp.log_answer_bytes + 256 * 1024  # the smallest frame allowed
        self.assertLessEqual(len(frame), floor, "it fits the smallest frame")

    def test_the_largest_accepted_list_of_attention_fits_the_shipped_frame(self) -> None:
        """The most items the settings accept, beside full warnings and a full log answer."""
        filler = '"\\' * 900
        (self.folder / DAY).write_text(
            "\n".join(record(number, filler) for number in range(1, 400)) + "\n", encoding="utf-8"
        )
        most = (
            20
            + (SETTINGS.mcp.frame_out_bytes - 12 * SETTINGS.mcp.log_answer_bytes - 262144) // 1024
        )
        self.endpoint = endpoint_over(self.reading, FullWarnings(), FullAttention(most))
        frame = encode_frame(
            _result_for(1, self.endpoint.call("log", {"limit": 2000}, lambda: False))
        )
        self.assertLessEqual(len(frame), SETTINGS.mcp.frame_out_bytes, "it fits the frame")

    def test_going_back_with_until_reaches_every_older_record_once(self) -> None:
        """Each call returns the newest page; `until` at the oldest time received moves back."""
        filler = "x" * 3000
        (self.folder / DAY).write_text(
            "\n".join(record(number, filler) for number in range(1, 201)) + "\n", encoding="utf-8"
        )
        seen: list[str] = []
        arguments: dict[str, object] = {"limit": 2000}
        for _ in range(50):
            payload = self.call(arguments)
            records = payload["records"]
            assert isinstance(records, list)  # noqa: S101 - narrows the type
            if not records:
                break
            seen = [str(item["action"]) for item in records] + seen
            if not payload["truncated"]:
                break
            arguments = {"limit": 2000, "until": str(records[0]["time_utc"])}
        self.assertEqual(seen, [f"a{number}" for number in range(1, 201)], "all, once, in order")


if __name__ == "__main__":
    unittest.main()
