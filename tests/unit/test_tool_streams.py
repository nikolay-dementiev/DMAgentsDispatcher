"""Tests of the tool-call readers: what a worker's event stream says it did, read as it grows."""

import json
import unittest
from pathlib import Path

from agents_dispatcher.adapters.system.tool_streams import ClaudeToolStream, CodexToolStream
from agents_dispatcher.application.ports import ToolCall

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def feed_in_pieces(
    stream: CodexToolStream | ClaudeToolStream, text: str, size: int
) -> list[ToolCall]:
    """Feed `text` in pieces of `size` characters and collect every call."""
    calls: list[ToolCall] = []
    for start in range(0, len(text), size):
        calls.extend(stream.feed(text[start : start + size]))
    return calls


class CodexToolStreamTests(unittest.TestCase):
    """Items of the Codex JSON events, read from a real capture."""

    def setUp(self) -> None:
        """Read the capture with a command execution in it."""
        self.text = (FIXTURES / "codex" / "exec_write_command.jsonl").read_text(encoding="utf-8")

    def test_a_completed_command_is_one_call_with_its_exit_status_and_output(self) -> None:
        """The started event is not a call; the completed one is, once."""
        (call,) = CodexToolStream().feed(self.text)
        self.assertEqual(call.name, "command", msg="the kind of call")
        self.assertEqual(call.detail, "/bin/zsh -lc 'printf hi > note.txt'", msg="the command")
        self.assertEqual(call.exit_code, 0, msg="the exit status")
        self.assertFalse(call.failed, msg="it succeeded")

    def test_the_result_does_not_depend_on_how_the_text_is_cut(self) -> None:
        """A line split between two chunks is read once, whole."""
        for size in (1, 7, 50, 1000):
            with self.subTest(size=size):
                calls = feed_in_pieces(CodexToolStream(), self.text, size)
                self.assertEqual(len(calls), 1, msg="one call however it is cut")

    def test_a_failed_command_is_marked_and_messages_and_junk_are_not_calls(self) -> None:
        """Non-zero status fails; narration and a line that is no JSON are skipped, not raised."""
        text = (
            "not json at all\n"
            + json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "x"}})
            + "\n"
            + json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "type": "command_execution",
                        "command": "false",
                        "aggregated_output": "boom",
                        "exit_code": 1,
                    },
                }
            )
            + "\n"
        )
        (call,) = CodexToolStream().feed(text)
        self.assertTrue(call.failed, msg="exit 1 is a failure")
        self.assertEqual(call.output, "boom", msg="the output is carried")

    def test_lines_the_parser_cannot_take_are_skipped_and_a_later_call_is_still_read(self) -> None:
        """A huge number and deep nesting from the worker never raise out of the reader."""
        call = json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "type": "command_execution",
                    "command": "true",
                    "aggregated_output": "",
                    "exit_code": 0,
                },
            }
        )
        text = "9" * 5000 + "\n" + "[" * 100000 + "]" * 100000 + "\n" + call + "\n"
        calls = CodexToolStream().feed(text)
        self.assertEqual(len(calls), 1, msg="only the real call is read")

    def test_a_line_past_the_bound_is_dropped_and_the_next_call_is_still_read(self) -> None:
        """A worker that never ends a line cannot make the reader hold all its output."""
        big = json.dumps(
            {
                "type": "item.completed",
                "item": {"type": "command_execution", "aggregated_output": "a" * 1000},
            }
        )
        small = json.dumps(
            {"type": "item.completed", "item": {"type": "command_execution", "exit_code": 0}}
        )
        stream = CodexToolStream(max_line_chars=300)
        calls = stream.feed(big[:500])
        calls += stream.feed(big[500:] + "\n" + small + "\n")
        self.assertEqual(len(calls), 1, msg="the oversized line is gone, the next one is read")
        self.assertFalse(calls[0].failed, msg="and it is the small call")


class ClaudeToolStreamTests(unittest.TestCase):
    """The documented stream-json shape, proven on a synthetic fixture."""

    def setUp(self) -> None:
        """Read the fixture."""
        self.text = (FIXTURES / "claude" / "stream_json_tools.jsonl").read_text(encoding="utf-8")

    def test_each_tool_use_is_paired_with_its_result(self) -> None:
        """Name and input from the use, output and failure from the result."""
        first, second = ClaudeToolStream().feed(self.text)
        self.assertEqual((first.name, first.detail), ("Bash", "ls -la"), msg="the shell call")
        self.assertIn("file.txt", first.output, msg="its output")
        self.assertFalse(first.failed, msg="it succeeded")
        self.assertEqual(second.name, "Read", msg="the second call")
        self.assertEqual(second.detail, "/work/missing.txt", msg="the path is the detail")
        self.assertTrue(second.failed, msg="the result says error")
        self.assertIn("does not exist", second.output, msg="a list of text blocks is joined")

    def test_the_result_does_not_depend_on_how_the_text_is_cut(self) -> None:
        """Same rule as for Codex."""
        for size in (1, 13, 200):
            with self.subTest(size=size):
                calls = feed_in_pieces(ClaudeToolStream(), self.text, size)
                self.assertEqual([c.name for c in calls], ["Bash", "Read"], msg="the same calls")

    def test_a_use_without_a_result_is_no_call_yet(self) -> None:
        """A call is written when it has an outcome."""
        line = json.dumps(
            {
                "type": "assistant",
                "message": {
                    "content": [{"type": "tool_use", "id": "t", "name": "Bash", "input": {}}]
                },
            }
        )
        self.assertEqual(ClaudeToolStream().feed(line + "\n"), [], msg="nothing yet")


if __name__ == "__main__":
    unittest.main()
