"""Tests of the reader of the work log files: real files, rotation, damage, links, the stop rule."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agents_dispatcher.adapters.system import work_log_listing
from agents_dispatcher.adapters.system.work_log_reader import FileLogReader
from agents_dispatcher.application.log_read import (
    LogAnswer,
    LogQuery,
    LogReadCancelledError,
    LogUnreadableError,
)

T0 = 1796203800.0  # 2026-12-02T09:30:00Z
DAY = "agentsd-2026-12-02"
READER = "agents_dispatcher.adapters.system.work_log_reader"
SECOND_LISTING = 2  # the listing that follows the first read, where a writer acts in these tests


def record(seconds: int, component: str = "cli") -> str:
    """Return one synthetic record line stamped `seconds` after T0."""
    stamp = f"2026-12-02T09:{30 + seconds // 60:02d}:{seconds % 60:02d}.000000Z"
    body = {
        "v": 1,
        "time_utc": stamp,
        "time_local": stamp,
        "kind": "action",
        "level": "info",
        "author": {"component": component},
        "action": f"a{seconds}",
        "exec": None,
        "result": None,
        "data": {},
    }
    return json.dumps(body)


def make(path: Path, *lines: str, end: bool = True) -> Path:
    """Write lines into a file (the last one with a line feed when `end`) and return it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(lines) + ("\n" if end else "")
    path.write_text(text, encoding="utf-8")
    return path


def query(**changes: object) -> LogQuery:
    """Return a query with wide bounds, overridden by `changes`."""
    base: dict[str, object] = {
        "limit": 100,
        "since": None,
        "until": None,
        "component": None,
        "run_id": None,
        "answer_bytes": 1_000_000,
    }
    base.update(changes)
    return LogQuery(**base)  # type: ignore[arg-type]


def actions(answer: LogAnswer) -> list[str]:
    """Return the action of each record of an answer, oldest first."""
    return [str(item.record["action"]) for item in answer.records]


class ReaderTests(unittest.TestCase):
    """What the reader returns from files it did not write."""

    def setUp(self) -> None:
        """Make a log folder and an outbox folder in a scratch place."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.folder = self.root / "logs"
        self.outbox = self.root / "outbox"
        self.folder.mkdir()
        self.outbox.mkdir()
        self.reader = FileLogReader(str(self.folder), str(self.outbox))

    def test_more_than_ten_rotated_files_come_in_time_order(self) -> None:
        """`.10.log` is read before `.2.log`: the order is by number, not by name."""
        for number in range(1, 13):
            make(self.folder / f"{DAY}.{number}.log", record(100 - number))
        make(self.folder / f"{DAY}.log", record(100))
        answer = self.reader.read(query())
        self.assertEqual(
            actions(answer),
            [f"a{100 - number}" for number in range(12, 0, -1)] + ["a100"],
            "the highest rotation number is the oldest",
        )

    def test_an_empty_or_missing_folder_is_an_empty_answer_and_nothing_is_made(self) -> None:
        """Reading creates nothing, not even the folder it was pointed at."""
        missing = FileLogReader(str(self.root / "nowhere"), str(self.root / "none-either"))
        answer = missing.read(query())
        self.assertEqual(answer.records, (), "no records")
        self.assertFalse((self.root / "nowhere").exists(), "the log folder was not made")
        make(self.folder / f"{DAY}.log", record(1))
        before = sorted(str(item) for item in self.root.rglob("*"))
        self.reader.read(query())
        self.reader.read(query(run_id="r1"))
        self.assertEqual(
            sorted(str(item) for item in self.root.rglob("*")), before, "the tree is unchanged"
        )

    def test_a_damaged_line_does_not_hide_its_neighbours_and_is_counted(self) -> None:
        """The records around it are shown; its place is told."""
        make(self.folder / f"{DAY}.log", record(1), "{broken", record(3), '{"v":2}', record(5))
        answer = self.reader.read(query())
        self.assertEqual(actions(answer), ["a1", "a3", "a5"], "the neighbours are shown")
        self.assertEqual(answer.damaged.count, 1, "the broken line is counted")
        self.assertEqual(answer.damaged.where, [f"{DAY}.log line 2"], "its place is named")
        self.assertEqual(answer.unknown_version.count, 1, "a record of version 2 is counted apart")

    def test_a_last_line_without_a_line_feed_is_told_not_shown_and_not_damaged(self) -> None:
        """A record cut off by a crash is neither shown nor counted as damage."""
        make(self.folder / f"{DAY}.log", record(1), record(2), end=False)
        answer = self.reader.read(query())
        self.assertEqual(actions(answer), ["a1"], "only the finished record is shown")
        self.assertEqual(answer.damaged.count, 0, "it is not damage")
        self.assertTrue(any(f"{DAY}.log" in note for note in answer.notes), "a note names the file")

    def test_a_line_longer_than_the_byte_bound_is_damaged_and_the_rest_is_read(self) -> None:
        """A line that cannot be held is told as too long; the next line is still read."""
        make(self.folder / f"{DAY}.log", record(1), "x" * 5000, record(3))
        answer = self.reader.read(query(answer_bytes=1000))
        self.assertEqual(actions(answer), ["a1", "a3"], "the lines around it are read")
        self.assertEqual(answer.damaged.count, 1, "the long line is counted")
        self.assertIn("too long", answer.damaged.where[0], "its cause is named")

    def test_a_file_that_cannot_be_read_names_itself(self) -> None:
        """An unreadable file is a failure that names it, never a quiet gap."""
        path = make(self.folder / f"{DAY}.log", record(1))
        path.chmod(0)
        self.addCleanup(path.chmod, 0o600)
        if os.access(path, os.R_OK):
            self.skipTest("this user can read a file with no permissions")
        with self.assertRaises(LogUnreadableError, msg="unreadable") as caught:
            self.reader.read(query())
        self.assertIn(f"{DAY}.log", str(caught.exception), "the message names the file")

    def test_a_fifo_with_a_log_name_does_not_block_the_read(self) -> None:
        """A FIFO is told and skipped; the other files are read."""
        os.mkfifo(self.folder / "agentsd-2026-12-01.log")
        make(self.folder / f"{DAY}.log", record(1))
        answer = self.reader.read(query())
        self.assertEqual(actions(answer), ["a1"], "the real file is read")
        self.assertTrue(any("agentsd-2026-12-01.log" in note for note in answer.notes), "told")

    def test_a_name_that_is_gone_before_the_open_is_not_an_error(self) -> None:
        """Retention or a rotation may remove a listed name first."""
        gone = make(self.folder / "agentsd-2026-12-01.log", record(1))
        make(self.folder / f"{DAY}.log", record(2))
        real = work_log_listing.daily_files

        def listing_then_remove(directory: str) -> work_log_listing.Listing:
            listed = real(directory)
            gone.unlink(missing_ok=True)
            return listed

        with mock.patch(f"{READER}.daily_files", side_effect=listing_then_remove):
            answer = self.reader.read(query())
        self.assertEqual(actions(answer), ["a2"], "the file that is gone is skipped")

    def test_a_rotation_between_the_listing_and_the_reading_loses_and_doubles_nothing(self) -> None:
        """After the first listing the files move up one number and a new current file appears."""
        make(self.folder / f"{DAY}.1.log", record(1), record(2))
        make(self.folder / f"{DAY}.log", record(3), record(4))
        real = work_log_listing.daily_files
        calls: list[int] = []

        def listing_then_rotate(directory: str) -> work_log_listing.Listing:
            listed = real(directory)
            calls.append(1)
            if len(calls) == 1:
                folder = Path(directory)
                os.link(folder / f"{DAY}.1.log", folder / f"{DAY}.2.log")
                (folder / f"{DAY}.1.log").unlink()
                os.link(folder / f"{DAY}.log", folder / f"{DAY}.1.log")
                (folder / f"{DAY}.log").unlink()
                make(folder / f"{DAY}.log", record(5))
            return listed

        with mock.patch(f"{READER}.daily_files", side_effect=listing_then_rotate):
            answer = self.reader.read(query())
        self.assertEqual(
            actions(answer), ["a1", "a2", "a3", "a4", "a5"], "every record once, in order"
        )
        self.assertEqual(answer.notes, (), "a read that settled says nothing")

    def test_a_log_that_keeps_changing_is_told(self) -> None:
        """When every listing shows a new file, the answer says it may be incomplete."""
        make(self.folder / f"{DAY}.log", record(1))
        real = work_log_listing.daily_files
        counter = [0]

        def always_new(directory: str) -> work_log_listing.Listing:
            counter[0] += 1
            name = f"agentsd-2026-12-0{counter[0] + 2}.log"
            make(Path(directory) / name, record(counter[0] + 1))
            return real(directory)

        with mock.patch(f"{READER}.daily_files", side_effect=always_new):
            answer = self.reader.read(query())
        self.assertTrue(any("changed while" in note for note in answer.notes), "told")

    def test_once_the_answer_is_full_older_files_are_not_opened(self) -> None:
        """The stop rule: files last changed before the oldest held record are not opened."""
        for index in range(1, 6):
            path = make(self.folder / f"agentsd-2026-12-0{index}.log", record(index * 10))
            os.utime(path, (T0 + index * 10, T0 + index * 10))
        newest = make(self.folder / "agentsd-2026-12-06.log", record(60), record(61))
        os.utime(newest, (T0 + 61, T0 + 61))
        opened: list[str] = []
        real = work_log_listing.open_regular

        def counting(path: Path) -> object:
            opened.append(path.name)
            return real(path)

        with mock.patch(f"{READER}.open_regular", side_effect=counting):
            answer = self.reader.read(query(limit=1))
        self.assertEqual(actions(answer), ["a61"], "the last record")
        self.assertTrue(answer.truncated, "older records exist")
        self.assertEqual(opened, ["agentsd-2026-12-06.log"], "no older file was opened")

    def test_a_daily_file_dated_after_the_window_is_not_opened(self) -> None:
        """A file dated more than a day after `until` is skipped; the next day's is not."""
        make(self.folder / f"{DAY}.log", record(1))
        make(self.folder / "agentsd-2026-12-03.log", record(2))
        make(self.folder / "agentsd-2026-12-09.log", record(3))
        opened: list[str] = []
        real = work_log_listing.open_regular

        def counting(path: Path) -> object:
            opened.append(path.name)
            return real(path)

        with mock.patch(f"{READER}.open_regular", side_effect=counting):
            answer = self.reader.read(query(until=T0 + 60))
        self.assertEqual(
            actions(answer),
            ["a1", "a2"],
            "records inside the window, even from the next day's file",
        )
        self.assertNotIn(
            "agentsd-2026-12-09.log", opened, "a file dated a week later is not opened"
        )
        self.assertIn(
            "agentsd-2026-12-03.log", opened, "a file a day later may hold zone-shifted records"
        )

    def test_a_rotated_file_with_a_newer_record_than_the_current_file_is_still_read(self) -> None:
        """The stop rule goes by change time, not by file order."""
        current = make(self.folder / f"{DAY}.log", record(10), record(11))
        rotated = make(self.folder / f"{DAY}.1.log", record(5), record(30))
        os.utime(current, (T0 + 11, T0 + 11))
        os.utime(rotated, (T0 + 30, T0 + 30))
        answer = self.reader.read(query(limit=1))
        self.assertEqual(actions(answer), ["a30"], "the newest record is in the older file")
        self.assertTrue(answer.truncated, "older records exist")

    def test_a_warning_that_records_are_missing_survives_a_crowd_of_other_notes(self) -> None:
        """Fifty-odd refused names must not push out the note about an undelivered run."""
        make(self.folder / "runs" / "r1" / "run.log", record(1))
        for number in range(60):
            os.mkfifo(self.folder / "runs" / "r1" / f"run.{number + 1}.log")
        (self.outbox / "r1.gap").write_text("12 records lost\n", encoding="utf-8")
        answer = self.reader.read(query(run_id="r1"))
        self.assertTrue(
            any("could not be delivered" in note for note in answer.notes),
            "the delivery warning is kept",
        )
        self.assertIn("more notes were left out", answer.notes, "the crowd is cut and says so")

    def test_a_link_or_pipe_in_the_place_of_a_log_file_is_told(self) -> None:
        """A name that is still there but was not opened is named, not passed over."""
        make(self.folder / f"{DAY}.log", record(1))
        os.mkfifo(self.folder / "agentsd-2026-12-03.log")
        answer = self.reader.read(query())
        self.assertEqual(actions(answer), ["a1"], "the real file is read")
        self.assertTrue(
            any("agentsd-2026-12-03.log is not a regular file" in note for note in answer.notes),
            "the pipe is named",
        )

    def test_a_gap_file_that_is_a_pipe_is_told_not_ignored(self) -> None:
        """The warning about lost records cannot vanish because its file is not a plain file."""
        make(self.folder / "runs" / "r1" / "run.log", record(1))
        os.mkfifo(self.outbox / "r1.gap")
        answer = self.reader.read(query(run_id="r1"))
        self.assertTrue(
            any("r1.gap is not a regular file" in note for note in answer.notes),
            "the pipe in the place of the gap file is named",
        )

    def test_a_file_that_grows_and_is_then_rotated_during_the_read_gives_up_its_new_records(
        self,
    ) -> None:
        """r1 and r2 are read; r3 is appended, the file moves to .1 and r4 starts a new file."""
        make(self.folder / f"{DAY}.log", record(1), record(2))
        real = work_log_listing.daily_files
        calls: list[int] = []

        def listing_after_growth(directory: str) -> work_log_listing.Listing:
            calls.append(1)
            if len(calls) == SECOND_LISTING:
                folder = Path(directory)
                with (folder / f"{DAY}.log").open("a", encoding="utf-8") as handle:
                    handle.write(record(3) + "\n")
                (folder / f"{DAY}.log").rename(folder / f"{DAY}.1.log")
                make(folder / f"{DAY}.log", record(4))
            return real(directory)

        with mock.patch(f"{READER}.daily_files", side_effect=listing_after_growth):
            answer = self.reader.read(query())
        self.assertEqual(actions(answer), ["a1", "a2", "a3", "a4"], "nothing lost, nothing doubled")
        self.assertEqual(answer.notes, (), "a read that settled says nothing")

    def test_a_file_cut_off_in_the_first_pass_is_read_whole_in_the_next(self) -> None:
        """A last line without its line feed is read again from its start once it is finished."""
        path = make(self.folder / f"{DAY}.log", record(1), record(2)[:20], end=False)
        real = work_log_listing.daily_files
        calls: list[int] = []

        def listing_after_finish(directory: str) -> work_log_listing.Listing:
            calls.append(1)
            if len(calls) == SECOND_LISTING:
                make(path, record(1), record(2), end=True)
            return real(directory)

        with mock.patch(f"{READER}.daily_files", side_effect=listing_after_finish):
            answer = self.reader.read(query())
        self.assertEqual(actions(answer), ["a1", "a2"], "the finished record is shown once")
        self.assertEqual(answer.notes, (), "a record read whole later is not told as cut off")

    def test_a_skipped_file_that_a_writer_changes_is_judged_again(self) -> None:
        """A file last changed before `since` is passed over until a writer adds to it."""
        old = make(self.folder / "agentsd-2026-12-01.log", record(1))
        os.utime(old, (T0 + 1, T0 + 1))
        current = make(self.folder / f"{DAY}.log", record(150))
        os.utime(current, (T0 + 150, T0 + 150))
        real = work_log_listing.daily_files
        calls: list[int] = []

        def listing_after_append(directory: str) -> work_log_listing.Listing:
            calls.append(1)
            if len(calls) == SECOND_LISTING:
                with old.open("a", encoding="utf-8") as handle:
                    handle.write(record(160) + "\n")
                os.utime(old, (T0 + 160, T0 + 160))
            return real(directory)

        with mock.patch(f"{READER}.daily_files", side_effect=listing_after_append):
            answer = self.reader.read(query(since=T0 + 100))
        self.assertEqual(actions(answer), ["a150", "a160"], "the appended record is found")

    def test_an_empty_outbox_is_not_told_as_held(self) -> None:
        """Nothing held means nothing to say."""
        make(self.folder / "runs" / "r1" / "run.log", record(1))
        (self.outbox / "r1.outbox").write_text("", encoding="utf-8")
        answer = self.reader.read(query(run_id="r1"))
        self.assertEqual(answer.notes, (), "an empty outbox says nothing")

    def test_a_cancelled_read_stops_between_files(self) -> None:
        """The check is made before each file: after one file is read the next is not opened."""
        for number in range(1, 4):
            make(self.folder / f"{DAY}.{number}.log", record(number))
        calls: list[int] = []

        def cancelled() -> bool:
            calls.append(1)
            return len(calls) > 1

        with (
            mock.patch(f"{READER}.open_regular", wraps=work_log_listing.open_regular) as opened,
            self.assertRaises(LogReadCancelledError, msg="the read was given up"),
        ):
            self.reader.read(query(), cancelled)
        self.assertEqual(opened.call_count, 1, "only the first file was opened")

    def test_a_cancel_inside_one_long_file_ends_the_read(self) -> None:
        """A single big file is not read to its end after the caller gave up."""
        make(self.folder / f"{DAY}.log", *(record(1) for _ in range(3000)))
        looks: list[int] = []

        def cancelled() -> bool:
            looks.append(1)
            return len(looks) > 1  # not before the file is opened, only inside it

        with self.assertRaises(LogReadCancelledError, msg="cancelled inside the file"):
            self.reader.read(query(limit=3000), cancelled)

    def test_an_until_at_the_end_of_the_calendar_is_an_answer_not_a_crash(self) -> None:
        """A day after 9999-12-31 does not exist; the file is simply not too new."""
        make(self.folder / f"{DAY}.log", record(1))
        until = 253402300799.0  # 9999-12-31T23:59:59Z
        self.assertEqual(actions(self.reader.read(query(until=until))), ["a1"], "read")

    def test_a_log_folder_that_is_a_file_is_unreadable(self) -> None:
        """Not a folder at all is a fault, not an empty log."""
        stray = self.root / "stray"
        stray.write_text("x", encoding="utf-8")
        with self.assertRaises(LogUnreadableError, msg="a file is not a log folder"):
            FileLogReader(str(stray), str(self.outbox)).read(query())

    def test_a_run_source_reads_only_that_runs_files_and_counts_them(self) -> None:
        """`run_id` reads `runs/<id>/` and nothing from the daily files."""
        make(self.folder / f"{DAY}.log", record(1))
        make(self.folder / "runs" / "r1" / "run.1.log", record(2))
        make(self.folder / "runs" / "r1" / "run.log", record(3))
        answer = self.reader.read(query(run_id="r1"))
        self.assertEqual(actions(answer), ["a2", "a3"], "only the run's records")
        self.assertEqual(answer.files_listed, 2, "two files were found")
        self.assertEqual(self.reader.read(query(run_id="r2")).files_listed, 0, "none for r2")

    def test_the_gap_file_and_a_held_outbox_are_told_for_a_run(self) -> None:
        """Records that could not be delivered are never silent."""
        make(self.folder / "runs" / "r1" / "run.log", record(1))
        (self.outbox / "r1.gap").write_text("12 records lost\n", encoding="utf-8")
        (self.outbox / "r1.outbox").write_text(record(2) + "\n", encoding="utf-8")
        answer = self.reader.read(query(run_id="r1"))
        joined = " ".join(answer.notes)
        self.assertIn("12 records lost", joined, "the gap text is a note")
        self.assertIn("held", joined, "the held outbox is told")
        self.assertNotIn("a2", joined, "the held records themselves are not printed")


if __name__ == "__main__":
    unittest.main()
