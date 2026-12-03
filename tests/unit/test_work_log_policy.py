"""Tests of the failure policy of the work log: what a record that cannot be written means."""

import json
import stat
import tempfile
import unittest
from datetime import UTC
from pathlib import Path

from agents_dispatcher.adapters.system.log_record import RecordKind, RecordLevel
from agents_dispatcher.adapters.system.work_log import FailurePolicy, WorkLog
from agents_dispatcher.application.errors import WorkLogError
from tests.support.work_log import IDENTITY, NOW

RUN = "run-1"


class Clock:
    """A clock the test moves."""

    def __init__(self) -> None:
        """Start at the shared instant."""
        self.now = NOW

    def __call__(self) -> float:
        """Return the current instant."""
        return self.now


class PolicyTestCase(unittest.TestCase):
    """A log folder the test can make unwritable and writable again."""

    def setUp(self) -> None:
        """Make the folders and the clock."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.folder = self.root / "logs"
        self.outbox = self.root / "outbox"
        self.moved = self.root / "logs-moved"
        self.folder.mkdir(mode=0o700)
        self.clock = Clock()
        self.addCleanup(self.allow)

    def make(self, policy: str, **changes: float) -> WorkLog:
        """Return a log under `policy` with the folders of this test."""
        values: dict[str, object] = {
            "name": policy,
            "window_s": 5.0,
            "outbox_bytes": 1_000_000,
            "batch_records": 2,
            "outbox_directory": str(self.outbox),
        }
        values.update(changes)
        return WorkLog(
            str(self.folder),
            UTC,
            1_048_576,
            self.clock,
            IDENTITY,
            policy=FailurePolicy(**values),  # type: ignore[arg-type]
        )

    def deny(self) -> None:
        """Make the log folder impossible to use: a plain file takes its name."""
        if self.folder.is_dir():
            self.folder.rename(self.moved)
        self.folder.write_text("not a folder", encoding="utf-8")

    def allow(self) -> None:
        """Give the log folder back."""
        if self.folder.is_file():
            self.folder.unlink()
        if self.moved.exists():
            self.moved.rename(self.folder)

    def note(self, log: WorkLog, text: str, run_id: str | None = RUN) -> None:
        """Write one note record."""
        log.write(
            RecordKind.ACTION,
            RecordLevel.INFO,
            "supervisor",
            "note",
            run_id=run_id,
            data={"text": text},
        )

    def texts(self) -> list[str]:
        """Return the texts of the records of the daily file, in order."""
        (path,) = self.folder.glob("agentsd-*.log")
        return [json.loads(line)["data"]["text"] for line in path.read_text().splitlines()]


class FailClosedTests(PolicyTestCase):
    """The default: a record that cannot be written is an error, never held."""

    def test_a_record_that_cannot_be_written_raises_and_nothing_is_held(self) -> None:
        """Under `fail_closed` a run's record is not buffered."""
        log = self.make("fail_closed")
        self.deny()
        with self.assertRaises(WorkLogError, msg="the write fails"):
            self.note(log, "lost")
        self.assertFalse(self.outbox.exists(), msg="no outbox was made")

    def test_the_guard_names_the_cause_at_once_and_none_while_the_log_works(self) -> None:
        """The watch loop learns of an unwritable log on its next poll."""
        log = self.make("fail_closed")
        self.assertIsNone(log.unavailable(RUN), msg="a working log is available")
        self.deny()
        cause = log.unavailable(RUN)
        self.assertIsNotNone(cause, msg="an unwritable log is named")
        self.assertIn("cannot write the work log", cause or "", msg="the cause is the error text")
        self.allow()
        self.assertIsNone(log.unavailable(RUN), msg="a log that works again is available again")


class BufferedActiveTests(PolicyTestCase):
    """An active run may go on for a bounded time while an outbox holds its records."""

    def test_a_record_of_a_run_is_held_in_a_private_outbox_and_delivered_in_order(self) -> None:
        """Held records come before the record that finds the log working again."""
        log = self.make("buffered_active")
        self.note(log, "before")
        self.deny()
        self.note(log, "held-1")
        self.note(log, "held-2")
        self.note(log, "held-3")
        (held,) = self.outbox.glob("*.outbox")
        self.assertEqual(stat.S_IMODE(held.stat().st_mode), 0o600, msg="the outbox is private")
        self.allow()
        self.note(log, "after")
        self.assertEqual(
            self.texts(),
            ["before", "held-1", "held-2", "held-3", "after"],
            msg="every record once, in order",
        )
        self.assertEqual(list(self.outbox.glob("*.outbox")), [], msg="the outbox is emptied")

    def test_a_record_that_belongs_to_no_run_is_never_held(self) -> None:
        """A new start is not an active run: it fails closed even under the buffered policy."""
        log = self.make("buffered_active")
        self.deny()
        with self.assertRaises(WorkLogError, msg="a record without a run is refused"):
            self.note(log, "start", run_id=None)

    def test_the_run_goes_on_inside_the_window_and_is_unavailable_after_it(self) -> None:
        """The guard says nothing until `buffered_active_s` has passed, then names the cause."""
        log = self.make("buffered_active", window_s=5.0)
        self.deny()
        self.assertIsNone(log.unavailable(RUN), msg="the first failure opens the window")
        self.clock.now += 4.0
        self.assertIsNone(log.unavailable(RUN), msg="inside the window")
        self.clock.now += 2.0
        self.assertIn(
            "cannot write the work log", log.unavailable(RUN) or "", msg="after the window"
        )

    def test_a_record_after_the_window_is_an_error(self) -> None:
        """Exhaustion by time stops holding."""
        log = self.make("buffered_active", window_s=5.0)
        self.deny()
        self.note(log, "held")
        self.clock.now += 6.0
        with self.assertRaises(WorkLogError, msg="the window is used up"):
            self.note(log, "too late")

    def test_a_record_past_the_outbox_bound_is_an_error(self) -> None:
        """Exhaustion by bytes stops holding."""
        log = self.make("buffered_active", outbox_bytes=600)
        self.deny()
        with self.assertRaises(WorkLogError, msg="the outbox is full"):
            for number in range(20):
                self.note(log, f"held-{number}")

    def test_a_working_log_resets_the_window_and_delivers_on_the_guard_poll(self) -> None:
        """A run that recovers keeps its full window for the next failure."""
        log = self.make("buffered_active", window_s=5.0)
        self.deny()
        self.note(log, "held")
        self.clock.now += 4.0
        self.allow()
        self.assertIsNone(log.unavailable(RUN), msg="the log works")
        self.assertEqual(self.texts(), ["held"], msg="the poll delivered the held record")
        self.deny()
        self.clock.now += 4.0
        self.assertIsNone(log.unavailable(RUN), msg="a new failure opens a new window")
