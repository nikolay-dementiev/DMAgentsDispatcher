"""Tests of the daily work-log file: named by the local date, private, flushed per record."""

import os
import stat
import tempfile
import unittest
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from agents_dispatcher.adapters.system.work_log_files import DailyLogFile
from agents_dispatcher.application.errors import WorkLogError

EAST = timezone(timedelta(hours=2))
KYIV = ZoneInfo("Europe/Kyiv")
ROTATE_BYTES = 1048576


def instant(text: str) -> float:
    """Return the epoch seconds of an ISO time with its offset."""
    return datetime.fromisoformat(text).timestamp()


def mode_of(path: Path) -> int:
    """Return the permission bits of a path."""
    return stat.S_IMODE(path.stat().st_mode)


class DailyLogFileTests(unittest.TestCase):
    """Where a record goes, who may read it and that it is on disk when the call returns."""

    def setUp(self) -> None:
        """Make an empty place for the log folder."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name) / "logs"

    def daily(self, zone: tzinfo = EAST) -> DailyLogFile:
        """Return the writer under test."""
        return DailyLogFile(str(self.folder), zone, ROTATE_BYTES)

    def test_a_record_is_appended_as_one_line_to_the_file_of_its_local_date(self) -> None:
        """The name is `agentsd-YYYY-MM-DD.log`; a second record goes below the first."""
        log = self.daily()
        now = instant("2026-12-02T20:30:05+02:00")
        log.append('{"a":1}', now)
        log.append('{"a":2}', now + 1)
        text = (self.folder / "agentsd-2026-12-02.log").read_text(encoding="utf-8")
        self.assertEqual(text, '{"a":1}\n{"a":2}\n', msg="two lines, in order")

    def test_the_file_is_owner_only_and_the_folder_is_owner_only(self) -> None:
        """0600 and 0700, whatever the umask of the process."""
        previous = os.umask(0)
        self.addCleanup(os.umask, previous)
        self.daily().append("{}", instant("2026-12-02T10:00:00+02:00"))
        self.assertEqual(mode_of(self.folder / "agentsd-2026-12-02.log"), 0o600, msg="the file")
        self.assertEqual(mode_of(self.folder), 0o700, msg="the folder")

    def test_a_folder_that_exists_keeps_its_mode(self) -> None:
        """Only a folder the writer makes is 0700."""
        previous = os.umask(0)
        self.addCleanup(os.umask, previous)
        self.folder.mkdir(mode=0o750)
        self.daily().append("{}", instant("2026-12-02T10:00:00+02:00"))
        self.assertEqual(mode_of(self.folder), 0o750, msg="the existing folder was not changed")

    def test_the_date_changes_at_local_midnight_not_at_utc_midnight(self) -> None:
        """23:59:59 and 00:00:00 at +02:00 are two files, while UTC says 21:59:59 and 22:00:00."""
        log = self.daily()
        log.append("before", instant("2026-12-02T23:59:59+02:00"))
        log.append("after", instant("2026-12-03T00:00:00+02:00"))
        self.assertEqual(
            sorted(path.name for path in self.folder.glob("agentsd-*.log")),
            ["agentsd-2026-12-02.log", "agentsd-2026-12-03.log"],
            msg="the day boundary is local",
        )

    def test_the_date_follows_the_zone_through_a_change_of_summer_time(self) -> None:
        """Kyiv moves to +03:00 on 2026-03-29; midnight after it is at 21:00 UTC, not 22:00."""
        log = self.daily(KYIV)
        log.append("a", instant("2026-03-28T21:59:59+00:00"))
        log.append("b", instant("2026-03-28T22:00:00+00:00"))
        log.append("c", instant("2026-03-29T20:59:59+00:00"))
        log.append("d", instant("2026-03-29T21:00:00+00:00"))
        names = {
            path.name: path.read_text(encoding="utf-8")
            for path in self.folder.glob("agentsd-*.log")
        }
        self.assertEqual(
            names,
            {
                "agentsd-2026-03-28.log": "a\n",
                "agentsd-2026-03-29.log": "b\nc\n",
                "agentsd-2026-03-30.log": "d\n",
            },
            msg="each record is in the file of its local date",
        )

    def test_every_record_is_flushed_to_disk_before_the_call_returns(self) -> None:
        """One fsync per record."""
        log = self.daily()
        with mock.patch("os.fsync", wraps=os.fsync) as fsync:
            log.append("one", instant("2026-12-02T10:00:00+02:00"))
            self.assertEqual(fsync.call_count, 1, msg="after the first record")
            log.append("two", instant("2026-12-02T10:00:01+02:00"))
            self.assertEqual(fsync.call_count, 2, msg="after the second record")

    def test_a_line_feed_inside_a_record_is_refused_so_one_record_stays_one_line(self) -> None:
        """The builder escapes it; the writer does not trust that."""
        with self.assertRaises(WorkLogError, msg="a split record is refused"):
            self.daily().append("first\nsecond", instant("2026-12-02T10:00:00+02:00"))

    def test_a_target_that_cannot_be_written_is_an_error_naming_the_path(self) -> None:
        """A folder where today's file should be."""
        self.folder.mkdir(mode=0o700)
        (self.folder / "agentsd-2026-12-02.log").mkdir()
        with self.assertRaises(WorkLogError) as caught:
            self.daily().append("{}", instant("2026-12-02T10:00:00+02:00"))
        self.assertIn("agentsd-2026-12-02.log", str(caught.exception), msg="the path is named")

    def test_a_link_at_the_target_is_never_followed(self) -> None:
        """Today's name is a symlink to another file: refused, the other file untouched."""
        self.folder.mkdir(mode=0o700)
        other = self.folder.parent / "other.txt"
        other.write_text("mine\n", encoding="utf-8")
        (self.folder / "agentsd-2026-12-02.log").symlink_to(other)
        with self.assertRaises(WorkLogError, msg="a link is refused"):
            self.daily().append("{}", instant("2026-12-02T10:00:00+02:00"))
        self.assertEqual(other.read_text(encoding="utf-8"), "mine\n", msg="the target is intact")

    def test_the_utc_zone_names_files_by_the_utc_date(self) -> None:
        """A display zone of UTC puts 23:30 UTC in that day's file."""
        self.daily(UTC).append("{}", instant("2026-12-02T23:30:00+00:00"))
        self.assertTrue((self.folder / "agentsd-2026-12-02.log").exists(), msg="the UTC date")

    def test_a_second_name_for_the_same_file_is_refused_and_the_file_is_untouched(self) -> None:
        """A hard link planted at today's name would let records land in another file."""
        self.folder.mkdir(mode=0o700)
        other = self.folder.parent / "other.txt"
        other.write_text("mine\n", encoding="utf-8")
        os.link(other, self.folder / "agentsd-2026-12-02.log")
        with self.assertRaises(WorkLogError, msg="a hard link is refused"):
            self.daily().append("{}", instant("2026-12-02T10:00:00+02:00"))
        self.assertEqual(other.read_text(encoding="utf-8"), "mine\n", msg="the file is intact")

    def test_folders_made_on_the_way_to_the_log_are_owner_only_and_existing_ones_keep_their_mode(
        self,
    ) -> None:
        """Only what the writer creates is 0700."""
        previous = os.umask(0)
        self.addCleanup(os.umask, previous)
        base = self.folder.parent
        (base / "kept").mkdir(mode=0o755)
        nested = DailyLogFile(str(base / "kept" / "new-a" / "new-b" / "logs"), EAST, ROTATE_BYTES)
        nested.append("{}", instant("2026-12-02T10:00:00+02:00"))
        self.assertEqual(mode_of(base / "kept"), 0o755, msg="the existing parent is unchanged")
        for name in ("new-a", "new-a/new-b", "new-a/new-b/logs"):
            with self.subTest(folder=name):
                self.assertEqual(mode_of(base / "kept" / name), 0o700, msg="made owner-only")


if __name__ == "__main__":
    unittest.main()
