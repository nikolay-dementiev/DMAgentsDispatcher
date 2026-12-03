"""Readers of the tool calls in a worker's event stream, fed with the output as it grows.

A reader keeps the unfinished last line until its end arrives, skips what is not an event it
knows, and never raises on text it cannot read: the stream is the worker's, not ours.
"""

import json
from collections.abc import Mapping

from agents_dispatcher.application.ports import ToolCall

_NOT_CALLS = frozenset({"agent_message", "reasoning"})


MAX_LINE_CHARS = 1_048_576


class _Lines:
    """Cuts a growing text into whole JSON objects, keeping the unfinished tail.

    A line longer than `max_chars` is dropped whole, however it is cut across feeds, so a worker
    that never ends a line cannot make the reader hold its output.
    """

    def __init__(self, max_chars: int = MAX_LINE_CHARS) -> None:
        """Start with nothing pending."""
        self._tail = ""
        self._max_chars = max_chars
        self._skipping = False

    def objects(self, chunk: str) -> list[Mapping[str, object]]:
        """Return the objects of the lines the chunk completed."""
        text = self._tail + chunk
        *whole, self._tail = text.split("\n")
        if self._skipping and whole:
            whole = whole[1:]  # the rest of the line that was dropped
            self._skipping = False
        if len(self._tail) > self._max_chars:
            self._tail = ""
            self._skipping = True
        found: list[Mapping[str, object]] = []
        for line in whole:
            if len(line) > self._max_chars:
                continue
            try:
                value = json.loads(line)
            except (ValueError, RecursionError):
                continue  # not an event; the worker's own text is not ours to judge here
            if isinstance(value, dict):
                found.append(value)
        return found


class CodexToolStream:
    """Reads the `--json` events of the Codex CLI: one call per completed non-message item."""

    def __init__(self, max_line_chars: int = MAX_LINE_CHARS) -> None:
        """Start with an empty stream."""
        self._lines = _Lines(max_line_chars)

    def feed(self, chunk: str) -> list[ToolCall]:
        """Return the calls that the lines completed by `chunk` report."""
        calls: list[ToolCall] = []
        for event in self._lines.objects(chunk):
            item = event.get("item")
            if event.get("type") != "item.completed" or not isinstance(item, dict):
                continue
            kind = str(item.get("type"))
            if kind in _NOT_CALLS:
                continue
            calls.append(_codex_call(kind, item))
        return calls


def _codex_call(kind: str, item: Mapping[str, object]) -> ToolCall:
    """Describe one completed item."""
    exit_code = item.get("exit_code")
    code = exit_code if isinstance(exit_code, int) else None
    detail = item.get("command") or item.get("query") or item.get("tool") or ""
    output = item.get("aggregated_output")
    failed = (code is not None and code != 0) or item.get("status") == "failed"
    return ToolCall(
        name="command" if kind == "command_execution" else kind,
        detail=str(detail),
        exit_code=code,
        output=output if isinstance(output, str) else "",
        failed=failed,
    )


class ClaudeToolStream:
    """Reads the documented `stream-json` events of Claude Code: a use paired with its result."""

    def __init__(self) -> None:
        """Start with an empty stream and no use waiting for a result."""
        self._lines = _Lines()
        self._waiting: dict[str, tuple[str, str]] = {}

    def feed(self, chunk: str) -> list[ToolCall]:
        """Return the calls whose results the lines completed by `chunk` carry."""
        calls: list[ToolCall] = []
        for event in self._lines.objects(chunk):
            message = event.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    self._waiting[str(block.get("id"))] = (
                        str(block.get("name")),
                        _claude_detail(block.get("input")),
                    )
                elif block.get("type") == "tool_result":
                    call = self._paired(block)
                    if call is not None:
                        calls.append(call)
        return calls

    def _paired(self, result: Mapping[str, object]) -> ToolCall | None:
        """Return the call a result completes, or None when its use was never seen."""
        waiting = self._waiting.pop(str(result.get("tool_use_id")), None)
        if waiting is None:
            return None
        name, detail = waiting
        return ToolCall(
            name=name,
            detail=detail,
            exit_code=None,
            output=_claude_text(result.get("content")),
            failed=result.get("is_error") is True,
        )


def _claude_detail(tool_input: object) -> str:
    """Return the most telling argument of a tool use: a command, a path, or the whole input."""
    if isinstance(tool_input, dict):
        for key in ("command", "file_path", "path", "pattern", "url", "query"):
            value = tool_input.get(key)
            if isinstance(value, str):
                return value
        return json.dumps(tool_input, sort_keys=True)
    return ""


def _claude_text(content: object) -> str:
    """Return the text of a result, which is a string or a list of text blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(block.get("text", "")) for block in content if isinstance(block, dict))
    return ""
