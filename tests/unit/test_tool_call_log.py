"""Tests of the tool-call log: one record per call, bounded and redacted."""

import json
import tempfile
import unittest
from datetime import UTC
from pathlib import Path
from typing import Any

from agents_dispatcher.adapters.system.tool_call_log import WorkToolCallLog
from agents_dispatcher.adapters.system.work_log import LogIdentity, WorkLog
from agents_dispatcher.application.ports import ToolCall
from agents_dispatcher.domain.run import RunId

NOW = 1796205005.25
IDENTITY = LogIdentity(process_name="agentsd", pid=4242, process_start=1796200000.5, caller=None)
RUN = RunId("6d1c0e5a-0000-4000-8000-000000000001")
DAILY = "agentsd-2026-12-02.log"
PATTERN = r"sk-[A-Za-z0-9]{10,}"


class ToolCallLogTests(unittest.TestCase):
    """What a tool-call record holds and what it never holds."""

    def setUp(self) -> None:
        """Make a log in a temporary folder and a tool-call log over it."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name) / "logs"
        log = WorkLog(
            str(self.folder), UTC, 1048576, lambda: NOW, IDENTITY, redaction_patterns=(PATTERN,)
        )
        self.calls = WorkToolCallLog(log, excerpt_bytes=12, redaction_patterns=(PATTERN,))

    def records(self) -> list[dict[str, Any]]:
        """Return every record of the daily file."""
        path = self.folder / DAILY
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_a_call_is_one_tool_call_record_of_its_run(self) -> None:
        """The record names the tool, the detail, the exit code and the output by size and hash."""
        self.calls.record(RUN, ToolCall("command", "ls", 0, "a\nb\n", failed=False))
        (record,) = self.records()
        self.assertEqual(record["kind"], "tool_call", msg="the kind")
        self.assertEqual(record["level"], "info", msg="a call that worked is info")
        self.assertEqual(record["author"]["run_id"], RUN.value, msg="the run")
        self.assertEqual(
            record["data"], {"name": "command", "detail": "ls", "failed": False}, msg="the call"
        )
        self.assertEqual(record["result"]["exit_code"], 0, msg="the exit code")
        self.assertEqual(record["result"]["output_bytes"], 4, msg="the size of the whole output")

    def test_the_name_of_a_tool_is_bound_too_because_the_worker_chooses_it(self) -> None:
        """A name of a million characters must not become a record of a million characters."""
        self.calls.record(RUN, ToolCall("n" * 100_000, "ls", 0, "", failed=False))
        (record,) = self.records()
        self.assertLessEqual(len(record["data"]["name"]), 40, msg="the name is cut to the bound")

    def test_a_failed_call_is_a_warning(self) -> None:
        """A reader scanning for trouble finds failed calls by level."""
        self.calls.record(RUN, ToolCall("Bash", "false", 1, "", failed=True))
        (record,) = self.records()
        self.assertEqual(record["level"], "warning", msg="the level of a failed call")
        self.assertTrue(record["data"]["failed"], msg="the failure is in the data too")

    def test_detail_and_output_are_redacted_and_cut(self) -> None:
        """A secret in a command or its output is never written, and neither is a long text."""
        call = ToolCall(
            "command",
            "curl sk-ABCDEFGHIJKL1234 " + "x" * 40,
            0,
            "k=sk-ABCDEFGHIJKL1234",
            failed=False,
        )
        self.calls.record(RUN, call)
        (record,) = self.records()
        self.assertNotIn("ABCDEFGH", json.dumps(record), msg="the secret is gone everywhere")
        self.assertLessEqual(len(record["data"]["detail"].encode()), 12 + 30, msg="detail is cut")
        self.assertEqual(record["result"]["excerpt"], "k=[redacted]", msg="the excerpt is redacted")

    def test_the_unavailable_note_is_an_observation_of_the_run(self) -> None:
        """A worker whose calls cannot be read says so once, in the log."""
        self.calls.unavailable(RUN, "claude", "no stream-json output")
        (record,) = self.records()
        self.assertEqual(record["kind"], "observation", msg="the kind")
        self.assertEqual(record["action"], "worker.tools_unavailable", msg="the action")
        self.assertEqual(
            record["data"],
            {"worker": "claude", "reason": "no stream-json output"},
            msg="who and why",
        )


if __name__ == "__main__":
    unittest.main()
