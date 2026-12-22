"""Tests of the listing of the work log files: only the names the writers make, no link followed."""

import os
import tempfile
import unittest
from pathlib import Path

from agents_dispatcher.adapters.system.work_log_listing import (
    daily_files,
    open_regular,
    run_files,
)


def make(path: Path, text: str = "x\n") -> Path:
    """Create a file, with its folders, and return it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class ListingTests(unittest.TestCase):
    """Which names are listed, in which order, and what is told about the rest."""

    def setUp(self) -> None:
        """Make an empty log folder."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.folder = self.root / "logs"
        self.folder.mkdir()

    def test_rotated_files_are_ordered_by_their_number_oldest_first(self) -> None:
        """`run.10.log` is older than `run.2.log`; the current file is the newest."""
        for name in ("run.log", "run.1.log", "run.2.log", "run.10.log", "run.9.log"):
            make(self.folder / "runs" / "r1" / name)
        listed = run_files(str(self.folder), "r1")
        self.assertEqual(
            [item.path.name for item in listed.files],
            ["run.10.log", "run.9.log", "run.2.log", "run.1.log", "run.log"],
            "the highest number is the oldest and the unnumbered file is the newest",
        )
        self.assertEqual(listed.notes, (), "nothing is told when every name is a log file")

    def test_daily_files_are_ordered_by_date_then_number(self) -> None:
        """An older date comes first whatever the numbers are."""
        for name in (
            "agentsd-2026-12-02.log",
            "agentsd-2026-12-01.log",
            "agentsd-2026-12-01.1.log",
            "agentsd-2026-12-02.3.log",
        ):
            make(self.folder / name)
        listed = daily_files(str(self.folder))
        self.assertEqual(
            [item.path.name for item in listed.files],
            [
                "agentsd-2026-12-01.1.log",
                "agentsd-2026-12-01.log",
                "agentsd-2026-12-02.3.log",
                "agentsd-2026-12-02.log",
            ],
            "dates ascend and inside a date the higher number is older",
        )

    def test_a_foreign_name_is_not_listed_and_not_told(self) -> None:
        """A name the writers never make is none of this reader's business."""
        make(self.folder / "notes.txt")
        make(self.folder / "agentsd-2026-12-01.log.bak")
        make(self.folder / "runs" / "r1" / "runfoo.log")
        self.assertEqual(
            daily_files(str(self.folder)).files, (), "no daily file among foreign names"
        )
        self.assertEqual(
            run_files(str(self.folder), "r1").files, (), "no run file among foreign names"
        )

    def test_a_missing_folder_has_no_files(self) -> None:
        """Nothing was ever logged: an empty list, no error."""
        missing = str(self.root / "nowhere")
        self.assertEqual(daily_files(missing).files, (), "a missing log folder lists nothing")
        self.assertEqual(run_files(missing, "r1").files, (), "a missing run folder lists nothing")

    def test_a_link_with_a_log_name_is_told_and_not_listed(self) -> None:
        """A link at a name of ours is never followed."""
        target = make(self.root / "outside.log")
        (self.folder / "agentsd-2026-12-01.log").symlink_to(target)
        listed = daily_files(str(self.folder))
        self.assertEqual(listed.files, (), "the link is not a log file")
        self.assertEqual(len(listed.notes), 1, "the skipped name is told once")
        self.assertIn("agentsd-2026-12-01.log", listed.notes[0], "the note names the file")

    def test_a_fifo_with_a_log_name_is_told_and_not_listed(self) -> None:
        """A FIFO at a name of ours must not be opened."""
        os.mkfifo(self.folder / "agentsd-2026-12-01.log")
        listed = daily_files(str(self.folder))
        self.assertEqual(listed.files, (), "the FIFO is not a log file")
        self.assertEqual(len(listed.notes), 1, "the skipped name is told")

    def test_a_linked_runs_folder_is_not_followed(self) -> None:
        """`runs` as a link leads nowhere: no file, a note."""
        real = self.root / "elsewhere"
        make(real / "r1" / "run.log")
        (self.folder / "runs").symlink_to(real)
        listed = run_files(str(self.folder), "r1")
        self.assertEqual(listed.files, (), "a file behind a linked `runs` is not listed")
        self.assertEqual(len(listed.notes), 1, "the link is told")
        self.assertIn("runs", listed.notes[0], "the note names the folder")

    def test_a_linked_run_folder_is_not_followed(self) -> None:
        """`runs/<id>` as a link leads nowhere either."""
        real = self.root / "elsewhere"
        make(real / "run.log")
        (self.folder / "runs").mkdir()
        (self.folder / "runs" / "r1").symlink_to(real)
        listed = run_files(str(self.folder), "r1")
        self.assertEqual(listed.files, (), "a file behind a linked run folder is not listed")
        self.assertEqual(len(listed.notes), 1, "the link is told")

    def test_open_regular_refuses_a_link_a_fifo_and_a_gone_name(self) -> None:
        """The open itself refuses what the listing missed (a swap after the listing)."""
        target = make(self.root / "outside.log")
        (self.folder / "x.log").symlink_to(target)
        os.mkfifo(self.folder / "y.log")
        self.assertIsNone(open_regular(self.folder / "x.log"), "a link is not opened")
        self.assertIsNone(open_regular(self.folder / "y.log"), "a FIFO is not opened, nor blocks")
        self.assertIsNone(open_regular(self.folder / "gone.log"), "a gone name is not an error")

    def test_open_regular_returns_the_descriptor_and_status_of_a_file(self) -> None:
        """A regular file opens with its size at that moment."""
        path = make(self.folder / "z.log", "abc\n")
        opened = open_regular(path)
        self.assertIsNotNone(opened, "a regular file opens")
        descriptor, status = opened  # type: ignore[misc]
        os.close(descriptor)
        self.assertEqual(status.st_size, 4, "the size is the one at the open")


if __name__ == "__main__":
    unittest.main()
