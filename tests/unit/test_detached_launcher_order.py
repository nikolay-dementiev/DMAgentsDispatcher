"""The launcher kills the supervisor before it closes the supervisor's input, never after.

A kill that follows the close races the supervisor: it may read the end of its input and start on
a part of the task before the signal lands. Real children cannot pin that order, so these tests
watch the order itself on a stand-in process.
"""

import contextlib
import os
import sys
import unittest
import uuid
from collections.abc import Callable
from typing import NoReturn
from unittest import mock

from agents_dispatcher.adapters.system.detached_launcher import (
    DetachedLauncherConfig,
    DetachedSupervisorLauncher,
)
from agents_dispatcher.application.errors import LaunchError
from agents_dispatcher.domain.run import RunId
from tests.support.process_kit import plain_starter

MODULE = "agents_dispatcher.adapters.system.subprocess_starter"


class _Input:
    """Standard input of the stand-in: a real pipe end that records its close."""

    def __init__(self, events: list[str], descriptor: int) -> None:
        """Keep the shared event list and the pipe end."""
        self._events = events
        self._descriptor = descriptor

    def fileno(self) -> int:
        """Return the pipe end the launcher writes to."""
        return self._descriptor

    def close(self) -> None:
        """Record the close."""
        self._events.append("close")


class _Process:
    """A stand-in for the supervisor process that records the order of kill and close."""

    def __init__(self, events: list[str], descriptor: int) -> None:
        """Give the process an input and a shared event list."""
        self._events = events
        self.pid = 4321
        self.stdin = _Input(events, descriptor)

    def kill(self) -> None:
        """Record the kill."""
        self._events.append("kill")

    def wait(self) -> int:
        """Return at once; the launcher reaps in a thread."""
        return 0


def _interrupted(*_arguments: object) -> NoReturn:
    raise KeyboardInterrupt


class HandOverOrderTests(unittest.TestCase):
    """What happens, and in which order, when the hand-over ends in each way."""

    def launch(
        self, brief: str, *, timeout_s: float = 5.0, select: Callable[..., object] | None = None
    ) -> list[str]:
        """Launch with a stand-in process; return the events, whatever the launch raised."""
        events: list[str] = []
        read_end, write_end = os.pipe()
        self.addCleanup(os.close, read_end)
        self.addCleanup(os.close, write_end)
        config = DetachedLauncherConfig(
            interpreter=sys.executable,
            bootstrap="/unused",
            leading_args=(),
            account_home="/home/example",
            account_user="example",
            path="/usr/bin:/bin",
            store_path="/state/example",
            user_settings="",
            write_timeout_s=timeout_s,
        )
        process = _Process(events, write_end)
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch(f"{MODULE}.subprocess.Popen", return_value=process))
            if select is not None:
                stack.enter_context(mock.patch(f"{MODULE}.select.select", side_effect=select))
            with contextlib.suppress(LaunchError, KeyboardInterrupt):
                DetachedSupervisorLauncher(config, plain_starter()).launch(
                    RunId(str(uuid.uuid4())), brief
                )
        return events

    def test_a_whole_hand_over_only_closes_the_input(self) -> None:
        """Nothing is killed when the brief was written."""
        self.assertEqual(self.launch("brief"), ["close"], msg="close, no kill")

    def test_a_hand_over_that_times_out_kills_before_it_closes(self) -> None:
        """The supervisor never sees the end of a part of the brief."""
        events = self.launch("x" * 1_000_000, timeout_s=0.3)
        self.assertEqual(events, ["kill", "close"], msg="kill first")

    def test_an_interrupt_during_the_hand_over_kills_before_it_closes(self) -> None:
        """The interrupt is raised on in the same way."""
        events = self.launch("x" * 1_000_000, select=_interrupted)
        self.assertEqual(events, ["kill", "close"], msg="kill first")


if __name__ == "__main__":
    unittest.main()
