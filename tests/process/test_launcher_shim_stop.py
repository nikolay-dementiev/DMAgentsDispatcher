"""The shim's stop keeps its time bound when `ps` is silent or cannot be started.

`_stop_group` is called here in-process with its signals recorded instead of sent; the fake `ps`
is a real child process that never prints.
"""

import signal
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from agents_dispatcher.adapters.system import launcher_shim
from tests.support.fake_executable import FakeExecutable, SourceRef
from tests.support.hard_timeout import HardTimeoutCase

GRACE_S = 0.5
SLOW_S = 30
MARGIN_S = 3.0  # far below SLOW_S, far above what a loaded machine needs to start a process
GROUP = 4_000_000  # never signalled: killpg is replaced
PS_SOURCE = SourceRef(
    kind="spec_excerpt",
    cli_name="ps",
    cli_version="27.2.1",  # the macOS release whose manual this is
    excerpt=(
        "-o      Display information associated with the space or comma separated "
        "list of keywords specified."
    ),
)


class _EndedWorker:
    """Stands for a worker that has already ended."""

    def poll(self) -> int:
        """Answer the exit status."""
        return 0


class ShimStopTests(HardTimeoutCase):
    """SIGKILL is sent when the grace period ends, whatever `ps` does."""

    def stop_with(self, ps: str) -> tuple[list[tuple[int, float]], list[str], float]:
        """Run the stop with `ps` in place of the real one; return signals, reports and start."""
        sent: list[tuple[int, float]] = []
        reports: list[str] = []
        began = time.monotonic()
        with (
            mock.patch.object(launcher_shim, "PS", ps),
            mock.patch.object(launcher_shim, "_report", reports.append),
            mock.patch("os.getpgrp", return_value=GROUP),
            mock.patch("os.killpg", lambda _g, number: sent.append((number, time.monotonic()))),
        ):
            launcher_shim._stop_group(_EndedWorker(), GRACE_S)  # type: ignore[arg-type]  # noqa: SLF001
        return sent, reports, began

    def assert_killed_in_time(self, sent: list[tuple[int, float]], began: float) -> None:
        """TERM first, then KILL, not before the grace period and not long after it."""
        self.assertEqual([n for n, _ in sent], [signal.SIGTERM, signal.SIGKILL], msg="signals")
        waited = sent[-1][1] - began
        self.assertGreaterEqual(waited, GRACE_S, msg="the group gets its whole grace period")
        self.assertLess(waited, GRACE_S + MARGIN_S, msg="a silent ps does not hold KILL back")

    def test_a_silent_ps_does_not_delay_the_kill_and_is_ended(self) -> None:
        """The look that never answers counts as "someone is still there"."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        fake = FakeExecutable("ps", f"exec /bin/sleep {SLOW_S}\n", PS_SOURCE)
        fake_path = fake.write_to(Path(folder.name))
        sent, reports, began = self.stop_with(str(fake_path))
        self.assert_killed_in_time(sent, began)
        looks = [line.split() for line in reports if line.startswith("PS ")]
        self.assertEqual([look[2] for look in looks], ["-9"] * len(looks), msg="each was killed")
        self.assertTrue(looks, msg="the silent look is reported")

    def test_a_ps_that_fails_does_not_say_that_the_group_is_empty(self) -> None:
        """No output from a failed look is no answer."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        fake = FakeExecutable("ps", "exit 1\n", PS_SOURCE)
        sent, _reports, began = self.stop_with(str(fake.write_to(Path(folder.name))))
        self.assert_killed_in_time(sent, began)

    def test_a_ps_that_cannot_be_started_still_ends_in_a_kill(self) -> None:
        """An error here must not end the shim before the group got SIGKILL."""
        sent, _reports, began = self.stop_with("/nonexistent/ps")
        self.assert_killed_in_time(sent, began)


if __name__ == "__main__":
    unittest.main()
