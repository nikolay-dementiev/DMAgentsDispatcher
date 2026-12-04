"""Tests of the rotation of a work-log file by size: nothing lost, nothing past the bound."""

import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import UTC, datetime
from pathlib import Path

from agents_dispatcher.adapters.system.work_log_files import DailyLogFile, RunLogFile

NOW = datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC).timestamp()
DAY = "agentsd-2026-12-02"
BOUND = 20


def record(letter: str, size: int = 9) -> str:
    """Return a record of `size` characters, which takes `size + 1` bytes with its line feed."""
    return letter * size


class RotationTests(unittest.TestCase):
    """A file that would grow past its bound is closed and a new one is started."""

    def setUp(self) -> None:
        """Make an empty place for the log folder."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name) / "logs"
        self.log = DailyLogFile(str(self.folder), UTC, BOUND)

    def names(self) -> list[str]:
        """Return the names of the files in the log folder."""
        return sorted(path.name for path in self.folder.iterdir() if path.suffix == ".log")

    def text(self, name: str) -> str:
        """Return the text of one file."""
        return (self.folder / name).read_text(encoding="utf-8")

    def test_a_file_that_stays_within_the_bound_is_not_rotated(self) -> None:
        """Two records of 10 bytes make exactly 20: at the bound, not past it."""
        self.log.append(record("a"), NOW)
        self.log.append(record("b"), NOW)
        self.assertEqual(self.names(), [f"{DAY}.log"], msg="one file")
        self.assertEqual(self.text(f"{DAY}.log"), "a" * 9 + "\n" + "b" * 9 + "\n", msg="both lines")

    def test_a_record_that_would_pass_the_bound_starts_a_new_file(self) -> None:
        """The old content moves to `.1.log` whole; the new file holds only the new record."""
        self.log.append(record("a"), NOW)
        self.log.append(record("b"), NOW)
        self.log.append(record("c"), NOW)
        self.assertEqual(self.names(), [f"{DAY}.1.log", f"{DAY}.log"], msg="one rotated file")
        self.assertEqual(self.text(f"{DAY}.1.log"), "a" * 9 + "\n" + "b" * 9 + "\n", msg="the old")
        self.assertEqual(self.text(f"{DAY}.log"), "c" * 9 + "\n", msg="the new")

    def test_older_rotated_files_move_up_and_none_is_lost(self) -> None:
        """After three rotations: `.1` is the newest rotated, `.3` the oldest."""
        for letter in "abcdefg":
            self.log.append(record(letter), NOW)
        self.assertEqual(
            self.names(),
            [f"{DAY}.1.log", f"{DAY}.2.log", f"{DAY}.3.log", f"{DAY}.log"],
            msg="the numbers",
        )
        order = (f"{DAY}.3.log", f"{DAY}.2.log", f"{DAY}.1.log", f"{DAY}.log")
        collected = "".join(self.text(name) for name in order)
        expected = "".join(letter * 9 + "\n" for letter in "abcdefg")
        self.assertEqual(collected, expected, msg="every record, in order")

    def test_a_record_larger_than_the_bound_is_written_whole_into_an_empty_file(self) -> None:
        """No empty rotated file is made for it, and nothing loops."""
        self.log.append(record("x", 50), NOW)
        self.assertEqual(self.names(), [f"{DAY}.log"], msg="one file")
        self.assertEqual(self.text(f"{DAY}.log"), "x" * 50 + "\n", msg="the whole record")

    def test_an_empty_file_that_exists_is_never_rotated_for_a_large_record(self) -> None:
        """An empty file is kept; no empty `.1.log` is made."""
        self.folder.mkdir(mode=0o700)
        (self.folder / f"{DAY}.log").touch(mode=0o600)
        self.log.append(record("x", 50), NOW)
        self.assertEqual(self.names(), [f"{DAY}.log"], msg="no rotated file")
        self.assertEqual(self.text(f"{DAY}.log"), "x" * 50 + "\n", msg="the whole record")

    def test_rotated_files_stay_private(self) -> None:
        """A rotated file keeps its 0600."""
        for letter in "abc":
            self.log.append(record(letter), NOW)
        mode = stat.S_IMODE((self.folder / f"{DAY}.1.log").stat().st_mode)
        self.assertEqual(mode, 0o600, msg="owner only")

    def test_the_file_of_a_run_rotates_the_same_way(self) -> None:
        """`run.log` becomes `run.1.log`."""
        run_log = RunLogFile(str(self.folder), "run-1", BOUND)
        for letter in "abc":
            run_log.append(record(letter))
        folder = self.folder / "runs" / "run-1"
        self.assertEqual(
            sorted(path.name for path in folder.iterdir()), ["run.1.log", "run.log"], msg="names"
        )
        self.assertEqual(
            (folder / "run.log").read_text(encoding="utf-8"), "c" * 9 + "\n", msg="the new file"
        )

    def test_the_bound_of_one_day_does_not_touch_another_days_file(self) -> None:
        """A new date is a new file; nothing is rotated for it."""
        self.log.append(record("a"), NOW)
        self.log.append(record("b"), NOW + 86400)
        self.assertEqual(
            self.names(), [f"{DAY}.log", "agentsd-2026-12-03.log"], msg="two days, no rotation"
        )

    def test_a_link_at_the_name_is_rotated_as_a_link_and_its_target_is_not_taken(self) -> None:
        """The rotated name is the link itself; the file it pointed to is untouched."""
        self.folder.mkdir(mode=0o700)
        target = self.folder.parent / ("a-long-name-of-a-foreign-file-" + "x" * 20)
        target.write_text("mine\n", encoding="utf-8")
        (self.folder / f"{DAY}.log").symlink_to(target)
        self.log.append(record("a"), NOW)
        self.assertTrue((self.folder / f"{DAY}.1.log").is_symlink(), msg="the link moved whole")
        self.assertEqual(target.read_text(encoding="utf-8"), "mine\n", msg="the target is intact")
        self.assertEqual(self.text(f"{DAY}.log"), "a" * 9 + "\n", msg="a fresh file was started")

    def test_threads_that_write_and_rotate_together_lose_no_record(self) -> None:
        """The MCP server writes from several threads into one file with a small bound."""
        log = DailyLogFile(str(self.folder), UTC, 200)
        errors: list[Exception] = []

        def work(letter: str) -> None:
            for number in range(40):
                try:
                    log.append(f"{letter}{number:03d}", NOW)
                except Exception as error:  # noqa: BLE001 - collected for the assertion
                    errors.append(error)

        threads = [threading.Thread(target=work, args=(letter,)) for letter in "abcdefgh"]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        written = sorted(
            line
            for path in self.folder.iterdir()
            for line in path.read_text(encoding="utf-8").splitlines()
        )
        expected = sorted(f"{letter}{number:03d}" for letter in "abcdefgh" for number in range(40))
        self.assertEqual(errors, [], msg="no write failed")
        self.assertEqual(written, expected, msg="every record is in some file, once")

    def test_processes_that_write_and_rotate_together_lose_no_record(self) -> None:
        """The CLI, the MCP server and every supervisor write one daily file."""
        script = (
            "import sys\n"
            "from datetime import UTC\n"
            "from agents_dispatcher.adapters.system.work_log_files import DailyLogFile\n"
            "log = DailyLogFile(sys.argv[1], UTC, 200)\n"
            "for number in range(60):\n"
            "    log.append(f'{sys.argv[2]}{number:03d}', 1796205005.0)\n"
        )
        children = [
            subprocess.Popen(  # noqa: S603 - fixed interpreter and script
                [sys.executable, "-c", script, str(self.folder), letter],
                stderr=subprocess.PIPE,
                text=True,
            )
            for letter in "abcd"
        ]
        failures = [child.communicate(timeout=120)[1] for child in children]
        written = sorted(
            line
            for path in self.folder.iterdir()
            if path.suffix == ".log"
            for line in path.read_text(encoding="utf-8").splitlines()
        )
        expected = sorted(f"{letter}{number:03d}" for letter in "abcd" for number in range(60))
        self.assertEqual(
            [c.returncode for c in children], [0] * 4, msg=f"no write failed {failures}"
        )
        self.assertEqual(written, expected, msg="every record is in some file, once")


if __name__ == "__main__":
    unittest.main()
