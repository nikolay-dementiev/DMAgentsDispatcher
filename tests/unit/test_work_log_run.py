"""Tests of the per-run work-log file: outside the sandbox, private, never through a link."""

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agents_dispatcher.adapters.system.work_log_files import RunLogFile
from agents_dispatcher.application.errors import WorkLogError

RUN_ID = "run-20261202-0001"
ROTATE_BYTES = 1048576


def mode_of(path: Path) -> int:
    """Return the permission bits of a path."""
    return stat.S_IMODE(path.stat().st_mode)


class RunLogFileTests(unittest.TestCase):
    """Where the file of one run lives, who may read it and what it refuses."""

    def setUp(self) -> None:
        """Make an empty place for the log folder."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.folder = self.root / "logs"

    def run_log(self, run_id: str = RUN_ID) -> RunLogFile:
        """Return the writer under test."""
        return RunLogFile(str(self.folder), run_id, ROTATE_BYTES)

    def test_records_go_below_runs_and_the_run_id_in_the_log_folder(self) -> None:
        """`<logging.directory>/runs/<run id>/run.log`, never inside the run's sandbox."""
        log = self.run_log()
        log.append('{"n":1}')
        log.append('{"n":2}')
        target = self.folder / "runs" / RUN_ID / "run.log"
        self.assertEqual(target.read_text(encoding="utf-8"), '{"n":1}\n{"n":2}\n', msg="in order")

    def test_every_folder_the_writer_makes_is_owner_only_and_the_file_is_0600(self) -> None:
        """The log folder, `runs` and the run's folder are 0700, whatever the umask."""
        previous = os.umask(0)
        self.addCleanup(os.umask, previous)
        self.run_log().append("{}")
        run_folder = self.folder / "runs" / RUN_ID
        self.assertEqual(mode_of(run_folder / "run.log"), 0o600, msg="the file")
        for folder in (run_folder, run_folder.parent, self.folder):
            with self.subTest(folder=folder.name):
                self.assertEqual(mode_of(folder), 0o700, msg="owner only")

    def test_a_folder_that_exists_keeps_its_mode(self) -> None:
        """The `runs` folder of an earlier run is not changed by a later one."""
        previous = os.umask(0)
        self.addCleanup(os.umask, previous)
        (self.folder / "runs").mkdir(mode=0o750, parents=True)
        self.run_log().append("{}")
        self.assertEqual(mode_of(self.folder / "runs"), 0o750, msg="the existing folder")

    def test_every_record_is_flushed_to_disk_before_the_call_returns(self) -> None:
        """One fsync per record."""
        log = self.run_log()
        with mock.patch("os.fsync", wraps=os.fsync) as fsync:
            log.append("one")
            log.append("two")
        self.assertEqual(fsync.call_count, 2, msg="one fsync per record")

    def test_a_run_id_that_could_leave_the_runs_folder_is_refused(self) -> None:
        """A separator or a parent step in the id never reaches the file system."""
        for bad in ("../x", "a/b", "..", ".", "", "a\x00b"):
            with self.subTest(run_id=bad), self.assertRaises(WorkLogError, msg="refused"):
                self.run_log(bad).append("{}")
        self.assertFalse(self.folder.exists(), msg="nothing was created for a refused id")

    def test_a_link_in_place_of_the_run_folder_is_refused_and_not_followed(self) -> None:
        """`runs/<id>` points at another folder: the other folder stays empty."""
        (self.folder / "runs").mkdir(mode=0o700, parents=True)
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (self.folder / "runs" / RUN_ID).symlink_to(elsewhere)
        with self.assertRaises(WorkLogError, msg="a linked folder is refused"):
            self.run_log().append("{}")
        self.assertEqual(list(elsewhere.iterdir()), [], msg="nothing was written through it")

    def test_a_link_in_place_of_the_file_is_refused_and_not_followed(self) -> None:
        """`run.log` points at another file: it is left as it was."""
        run_folder = self.folder / "runs" / RUN_ID
        run_folder.mkdir(mode=0o700, parents=True)
        other = self.root / "other.txt"
        other.write_text("mine\n", encoding="utf-8")
        (run_folder / "run.log").symlink_to(other)
        with self.assertRaises(WorkLogError, msg="a linked file is refused"):
            self.run_log().append("{}")
        self.assertEqual(other.read_text(encoding="utf-8"), "mine\n", msg="the target is intact")

    def test_the_error_names_the_file_it_could_not_write(self) -> None:
        """A folder where the file should be."""
        run_folder = self.folder / "runs" / RUN_ID
        (run_folder / "run.log").mkdir(mode=0o700, parents=True)
        with self.assertRaises(WorkLogError) as caught:
            self.run_log().append("{}")
        self.assertIn("run.log", str(caught.exception), msg="the path is named")


if __name__ == "__main__":
    unittest.main()
