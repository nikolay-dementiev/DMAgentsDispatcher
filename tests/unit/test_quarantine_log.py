"""Tests of the quarantine and residual records in the work log and of the time text of a note."""

import stat
import tempfile
import unittest
from pathlib import Path

from agents_dispatcher.adapters.system.decision_log import FileQuarantineLog, FileResidualLog
from agents_dispatcher.adapters.system.timestamps import iso_utc
from agents_dispatcher.application.errors import DecisionLogError
from tests.support.run_spies import RUN_ID
from tests.support.work_log import make_work_log, read_records


class QuarantineLogTests(unittest.TestCase):
    """One record per event, in the private file the other SDK records use."""

    def setUp(self) -> None:
        """Create a private place for the log folder."""
        self._root = tempfile.TemporaryDirectory()
        self.addCleanup(self._root.cleanup)
        self.folder = Path(self._root.name) / "logs"
        self.log = FileQuarantineLog(make_work_log(self.folder))

    def test_a_line_is_one_record_and_kept_private(self) -> None:
        """The text arrives whole in the record and only the owner can read the file."""
        self.log.record("2026-11-21T10:00:00Z QUARANTINE_RELEASED run=abc")
        self.log.record("second\nline")
        first, second = read_records(self.folder)
        (path,) = self.folder.glob("agentsd-*.log")
        self.assertEqual(first["action"], "quarantine.event", msg="the action")
        self.assertEqual(
            first["data"],
            {"line": "2026-11-21T10:00:00Z QUARANTINE_RELEASED run=abc"},
            msg="the text",
        )
        self.assertEqual(second["data"], {"line": "second\nline"}, msg="a break stays inside")
        self.assertEqual(len(path.read_text(encoding="utf-8").splitlines()), 2, msg="two lines")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, msg="private file")

    def test_control_characters_in_a_line_are_made_visible_not_written(self) -> None:
        """An error text from outside must not move the cursor or recolour a terminal."""
        self.log.record("error=\x1b[31mred\x07 end")
        (path,) = self.folder.glob("agentsd-*.log")
        text = path.read_text(encoding="utf-8")
        self.assertNotIn("\x1b", text, msg="no escape character reaches the file")
        self.assertNotIn("\x07", text, msg="and no bell")

    def test_a_log_that_cannot_be_written_is_an_error_not_silence(self) -> None:
        """A release that cannot be recorded is shown to the owner."""
        blocker = Path(self._root.name) / "file"
        blocker.write_text("x", encoding="utf-8")
        with self.assertRaises(DecisionLogError, msg="the failure surfaces"):
            FileQuarantineLog(make_work_log(blocker / "logs")).record("line")


class ResidualLogTests(unittest.TestCase):
    """One record per process that could not be ruled out, with the run and the time."""

    def test_each_name_is_one_record_with_the_run_and_both_times(self) -> None:
        """A reader of the log can tie the record to the run and to the moment."""
        with tempfile.TemporaryDirectory() as root:
            FileResidualLog(make_work_log(root)).unreadable(RUN_ID, ("pid 5", "pid 6"))
            records = read_records(root)
        self.assertEqual(
            [(r["action"], r["author"]["run_id"], r["data"]) for r in records],  # type: ignore[index]
            [
                ("residual.unreadable", RUN_ID.value, {"name": "pid 5"}),
                ("residual.unreadable", RUN_ID.value, {"name": "pid 6"}),
            ],
            msg="one record each",
        )
        self.assertEqual(records[0]["kind"], "observation", msg="an observation of the reaper")
        self.assertEqual(records[0]["author"]["component"], "reaper", msg="the component")  # type: ignore[index]

    def test_a_held_record_says_the_process_started_outside_the_runs_life(self) -> None:
        """The spared process may be older than the run or later than its last sign of life."""
        with tempfile.TemporaryDirectory() as root:
            FileResidualLog(make_work_log(root)).held(RUN_ID, ("pid 7",))
            (record,) = read_records(root)
        self.assertEqual(record["action"], "residual.held", msg="the action")
        self.assertEqual(
            record["data"],
            {"name": "pid 7", "note": "started outside the run's life"},
            msg="neither claims it came late nor that it came early",
        )

    def test_a_record_that_no_sign_of_life_was_found_names_the_run(self) -> None:
        """The run left nothing the reaper could see."""
        with tempfile.TemporaryDirectory() as root:
            FileResidualLog(make_work_log(root)).unseen(RUN_ID)
            (record,) = read_records(root)
        self.assertEqual(record["action"], "residual.unseen", msg="the action")
        self.assertEqual(record["author"]["run_id"], RUN_ID.value, msg="the run")  # type: ignore[index]

    def test_a_log_that_cannot_be_written_raises_the_log_error(self) -> None:
        """The caller decides what a lost record means; the log never hides it."""
        with tempfile.TemporaryDirectory() as root:
            blocker = Path(root) / "file"
            blocker.write_text("x", encoding="utf-8")
            log = FileResidualLog(make_work_log(blocker / "logs"))
            with self.assertRaises(DecisionLogError, msg="surfaces"):
                log.unreadable(RUN_ID, ("pid 5",))


class TimestampTests(unittest.TestCase):
    """The text of an epoch time in a note or a log line."""

    def test_epoch_zero_is_the_start_of_1970_in_utc(self) -> None:
        """Whole seconds, always UTC, always with the Z suffix."""
        self.assertEqual(iso_utc(0.0), "1970-01-01T00:00:00Z", msg="epoch zero")

    def test_fractions_are_dropped_and_the_date_follows_the_clock(self) -> None:
        """A day later and 59.9 seconds in is still the same whole second."""
        self.assertEqual(iso_utc(86_400 + 59.9), "1970-01-02T00:00:59Z", msg="whole seconds")


if __name__ == "__main__":
    unittest.main()
