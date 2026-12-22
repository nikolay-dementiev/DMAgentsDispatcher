"""Tests of the retention pass on the MCP path: starting runs keeps the log folder in bounds."""

import threading
import unittest
from collections.abc import Callable, Sequence

from agents_dispatcher.application.reply import Answer, Success
from agents_dispatcher.application.tool_outcome import ToolOutcome
from agents_dispatcher.composition.mcp import RetainingEndpoint


class SpyEndpoint:
    """Records the calls it receives and answers each with an empty outcome."""

    def __init__(self, events: list[str]) -> None:
        """Share the list the retention spy writes to, so the order is visible."""
        self.events = events

    def tools(self) -> Sequence[dict[str, object]]:
        """Return one tool description."""
        return [{"name": "start"}]

    def call(
        self,
        name: str,
        arguments: object,  # noqa: ARG002 - the port's signature
        cancelled: Callable[[], bool],  # noqa: ARG002 - the port's signature
    ) -> ToolOutcome:
        """Record the call."""
        self.events.append(f"call:{name}")
        return ToolOutcome(Success(Answer({}, went_well=True)))


class RetainingEndpointTests(unittest.TestCase):
    """The pass runs before a run is started and never for the read-only tools."""

    def setUp(self) -> None:
        """Wrap a spy endpoint with a spy pass."""
        self.events: list[str] = []
        self.endpoint = RetainingEndpoint(
            SpyEndpoint(self.events), lambda: self.events.append("retention")
        )

    def call(self, name: str) -> None:
        """Call one tool with no arguments."""
        self.endpoint.call(name, {}, threading.Event().is_set)

    def test_a_start_applies_the_retention_before_it_runs(self) -> None:
        """The start is the call that makes the log grow for a long time."""
        self.call("start")
        self.assertEqual(self.events, ["retention", "call:start"], msg="pass first, then the start")

    def test_the_other_tools_leave_the_log_folder_alone(self) -> None:
        """Status, wait, report, stop and route add no runs."""
        for name in ("route", "status", "wait", "stop", "report"):
            self.call(name)
        self.assertNotIn("retention", self.events, msg="no pass for a read or a stop")

    def test_the_tool_list_is_the_wrapped_one(self) -> None:
        """The wrapper adds no tool."""
        self.assertEqual(self.endpoint.tools(), [{"name": "start"}], msg="same definitions")


if __name__ == "__main__":
    unittest.main()
