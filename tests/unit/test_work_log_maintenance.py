"""Tests of the retention pass the SDK runs on its own log: what it removes is recorded."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agents_dispatcher.adapters.system.work_log_maintenance import FileActionLog, run_retention
from agents_dispatcher.adapters.system.work_log_retention import LogExpiry
from tests.support.work_log import NOW, make_work_log

DAY_S = 86400
OLD = NOW - 31 * DAY_S


def older_than(days: int) -> LogExpiry:
    """Return the decision the pass is given: a file last written more than `days` before now."""
    return lambda _states: lambda state: NOW - state.mtime_ns / 1e9 > days * DAY_S


def read_records(folder: Path) -> list[dict[str, object]]:
    """Return the records of today's file; the old file of these tests holds no record."""
    today = folder / "agentsd-2026-12-02.log"
    return (
        [json.loads(line) for line in today.read_text(encoding="utf-8").splitlines()]
        if today.exists()
        else []
    )


def old_file(path: Path) -> Path:
    """Create a file that is older than the retention."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n", encoding="utf-8")
    os.utime(path, (OLD, OLD))
    return path


class RunRetentionTests(unittest.TestCase):
    """The pass removes, and says what it did."""

    def setUp(self) -> None:
        """Make a log folder with one old daily file."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name) / "logs"
        self.old = old_file(self.folder / "agentsd-2026-10-01.log")
        self.log = make_work_log(self.folder)

    def test_removed_files_are_counted_in_one_record(self) -> None:
        """Nothing disappears without a trace."""
        run_retention(str(self.folder), older_than(30), self.log)
        self.assertFalse(self.old.exists(), msg="the old file is gone")
        (record,) = read_records(self.folder)
        self.assertEqual(record["action"], "log.retention", msg="the action")
        self.assertEqual(record["data"], {"removed": 1, "failed": 0}, msg="the count")

    def test_a_pass_that_removes_nothing_writes_nothing(self) -> None:
        """A quiet log stays quiet."""
        run_retention(str(self.folder), older_than(100000), self.log)
        self.assertEqual(len(read_records(self.folder)), 0, msg="no record")

    def test_a_file_that_cannot_be_removed_is_a_warning_record_with_the_path(self) -> None:
        """Never silent."""
        real_unlink = Path.unlink

        def unlink(path: Path, *args: object, **kwargs: object) -> None:
            if path == self.old:
                message = "denied"
                raise PermissionError(message)
            real_unlink(path, *args, **kwargs)  # type: ignore[arg-type]

        with mock.patch.object(Path, "unlink", unlink):
            run_retention(str(self.folder), older_than(30), self.log)
        failures = [r for r in read_records(self.folder) if r["action"] == "log.retention_failed"]
        self.assertEqual(len(failures), 1, msg="one failure record")
        self.assertEqual(failures[0]["level"], "warning", msg="a warning")
        self.assertEqual(failures[0]["kind"], "log_failure", msg="a log failure")
        self.assertIn("agentsd-2026-10-01.log", str(failures[0]["data"]), msg="the path is named")
        self.assertIn("denied", str(failures[0]["data"]), msg="the cause is named")


class FileActionLogTests(unittest.TestCase):
    """The writer behind the command line's action records."""

    def test_an_action_is_one_record_of_the_caller_component(self) -> None:
        """Action name and data."""
        with tempfile.TemporaryDirectory() as root:
            FileActionLog(make_work_log(root)).record(
                "cli.command", {"command": "stop", "exit_code": 0}
            )
            (record,) = read_records(Path(root))
        self.assertEqual(record["action"], "cli.command", msg="the action")
        self.assertEqual(record["author"]["component"], "cli", msg="the component")  # type: ignore[index]
        self.assertEqual(record["data"], {"command": "stop", "exit_code": 0}, msg="the data")


if __name__ == "__main__":
    unittest.main()
