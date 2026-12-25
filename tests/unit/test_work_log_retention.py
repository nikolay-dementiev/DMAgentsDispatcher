"""Tests of the retention of the work log: only files this SDK named, never through a link."""

import os
import tempfile
import unittest
from collections.abc import Callable, Sequence
from pathlib import Path
from unittest import mock

from agents_dispatcher.adapters.system.work_log_retention import LogExpiry, apply_retention
from agents_dispatcher.domain.retention import FileState

DAY_S = 86400
NOW = 1796236205.0
OLD = NOW - 31 * DAY_S
YOUNG = NOW - 29 * DAY_S
R1 = "11111111-1111-4111-8111-111111111111"
R2 = "22222222-2222-4222-8222-222222222222"
HELD = "33333333-3333-4333-8333-333333333333"
GONE = "44444444-4444-4444-8444-444444444444"


def older_than(days: int) -> LogExpiry:
    """Return the decision the pass is given: a file last written more than `days` before now."""
    return lambda _states: lambda state: NOW - state.mtime_ns / 1e9 > days * DAY_S


def make(path: Path, mtime: float, text: str = "x\n") -> Path:
    """Create a file with a modification time and return it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime, mtime))
    return path


class RetentionTests(unittest.TestCase):
    """Which files go and which stay."""

    def setUp(self) -> None:
        """Make an empty place for the log folder."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.folder = self.root / "logs"
        self.folder.mkdir()

    def apply(
        self, days: int = 30, kept: frozenset[str] | None = frozenset()
    ) -> tuple[list[str], list[str]]:
        """Apply retention and return the removed names and the failed names."""
        report = apply_retention(str(self.folder), older_than(days), kept)
        removed = sorted(str(path.relative_to(self.folder)) for path in report.removed)
        failed = sorted(str(path.relative_to(self.folder)) for path, _ in report.failed)
        return removed, failed

    def test_an_old_daily_file_and_its_rotated_files_are_removed(self) -> None:
        """Past the retention, the plain and the numbered names go."""
        names = ("agentsd-2026-10-01.log", "agentsd-2026-10-01.1.log", "agentsd-2026-10-01.12.log")
        for name in names:
            make(self.folder / name, OLD)
        removed, failed = self.apply()
        self.assertEqual(removed, sorted(names), msg="all three are removed")
        self.assertEqual(failed, [], msg="nothing failed")
        self.assertEqual(list(self.folder.iterdir()), [], msg="the folder is empty")

    def test_a_young_file_is_kept_and_so_is_one_exactly_at_the_limit(self) -> None:
        """Older than the limit goes; at the limit stays."""
        make(self.folder / "agentsd-2026-11-10.log", YOUNG)
        make(self.folder / "agentsd-2026-11-02.log", NOW - 30 * DAY_S)
        self.assertEqual(self.apply(), ([], []), msg="nothing removed")
        self.assertEqual(len(list(self.folder.iterdir())), 2, msg="both stay")

    def test_a_file_with_another_name_is_never_removed_however_old(self) -> None:
        """Names that only look like a log, and an old text log of an earlier version."""
        names = (
            "notes.txt",
            "sdk.log",
            "agentsd-2026-10-01.log.bak",
            "agentsd-2026-10-01.log.old",
            "xagentsd-2026-10-01.log",
            "agentsd-2026-1-1.log",
            "agentsd-latest.log",
            "run-42.log",
            "agentsd.lock",
        )
        for name in names:
            make(self.folder / name, OLD)
        self.assertEqual(self.apply(), ([], []), msg="nothing removed")
        self.assertEqual(
            sorted(path.name for path in self.folder.iterdir()), sorted(names), msg="all stay"
        )

    def test_a_link_with_a_log_name_is_left_and_its_target_is_untouched(self) -> None:
        """The link is not removed and not followed."""
        other = make(self.root / "other.txt", OLD, "mine\n")
        (self.folder / "agentsd-2026-10-01.log").symlink_to(other)
        self.assertEqual(self.apply(), ([], []), msg="nothing removed")
        link = self.folder / "agentsd-2026-10-01.log"
        self.assertTrue(link.is_symlink(), msg="the link stays")
        self.assertEqual(other.read_text(encoding="utf-8"), "mine\n", msg="the target stays")

    def test_a_folder_with_a_log_name_is_left_alone(self) -> None:
        """Only files are removed."""
        (self.folder / "agentsd-2026-10-01.log").mkdir()
        os.utime(self.folder / "agentsd-2026-10-01.log", (OLD, OLD))
        self.assertEqual(self.apply(), ([], []), msg="nothing removed")
        self.assertTrue((self.folder / "agentsd-2026-10-01.log").is_dir(), msg="the folder stays")

    def test_old_run_files_go_and_an_emptied_run_folder_goes_with_them(self) -> None:
        """`runs/<id>/run.log` and `run.1.log`."""
        make(self.folder / "runs" / R1 / "run.log", OLD)
        make(self.folder / "runs" / R1 / "run.1.log", OLD)
        removed, _ = self.apply()
        self.assertEqual(removed, [f"runs/{R1}/run.1.log", f"runs/{R1}/run.log"], msg="both files")
        self.assertFalse((self.folder / "runs" / R1).exists(), msg="the emptied folder is gone")
        self.assertTrue((self.folder / "runs").is_dir(), msg="`runs` itself stays")

    def test_a_run_folder_that_holds_a_foreign_file_stays_with_it(self) -> None:
        """Only the SDK's own file is removed."""
        make(self.folder / "runs" / R1 / "run.log", OLD)
        foreign = make(self.folder / "runs" / R1 / "keep.txt", OLD)
        self.apply()
        self.assertTrue(foreign.exists(), msg="the foreign file stays")
        self.assertFalse((self.folder / "runs" / R1 / "run.log").exists(), msg="ours went")

    def test_a_young_run_file_stays(self) -> None:
        """Age counts for the run files too."""
        make(self.folder / "runs" / R1 / "run.log", YOUNG)
        self.assertEqual(self.apply(), ([], []), msg="nothing removed")

    def test_a_folder_that_no_run_id_names_is_not_looked_into(self) -> None:
        """Only what this SDK named: the folder too, also when its name is no UTF-8."""
        foreign = make(self.folder / "runs" / "mine" / "run.log", OLD)
        named: list[FileState] = []

        def expiry(states: Sequence[FileState]) -> Callable[[FileState], bool]:
            named.extend(states)
            return lambda _state: True

        report = apply_retention(str(self.folder), expiry)
        self.assertEqual((report.removed, named), ((), []), msg="neither named nor removed")
        self.assertTrue(foreign.exists(), msg="stays")

    def test_a_linked_run_folder_is_not_followed(self) -> None:
        """`runs/<id>` points at another folder with an old `run.log`: untouched."""
        elsewhere = self.root / "elsewhere"
        make(elsewhere / "run.log", OLD)
        (self.folder / "runs").mkdir()
        (self.folder / "runs" / R2).symlink_to(elsewhere)
        self.assertEqual(self.apply(), ([], []), msg="nothing removed")
        self.assertTrue((elsewhere / "run.log").exists(), msg="the other folder is untouched")

    def test_a_linked_runs_folder_is_not_followed(self) -> None:
        """`runs` itself is a link: nothing below it is touched."""
        elsewhere = self.root / "elsewhere"
        make(elsewhere / R1 / "run.log", OLD)
        (self.folder / "runs").symlink_to(elsewhere)
        self.assertEqual(self.apply(), ([], []), msg="nothing removed")
        self.assertTrue((elsewhere / R1 / "run.log").exists(), msg="the other side is untouched")

    def test_a_folder_named_run_log_inside_a_run_folder_is_left_alone(self) -> None:
        """Only files."""
        (self.folder / "runs" / R1 / "run.log").mkdir(parents=True)
        os.utime(self.folder / "runs" / R1 / "run.log", (OLD, OLD))
        self.assertEqual(self.apply(), ([], []), msg="nothing removed")

    def test_a_file_that_cannot_be_removed_is_reported_and_the_others_still_go(self) -> None:
        """Never silent, never fatal."""
        stuck = make(self.folder / "agentsd-2026-10-01.log", OLD)
        make(self.folder / "agentsd-2026-10-02.log", OLD)
        real_unlink = Path.unlink

        def unlink(path: Path, *args: object, **kwargs: object) -> None:
            if path == stuck:
                message = "denied"
                raise PermissionError(message)
            real_unlink(path, *args, **kwargs)  # type: ignore[arg-type]

        with mock.patch.object(Path, "unlink", unlink):
            removed, failed = self.apply()
        self.assertEqual(removed, ["agentsd-2026-10-02.log"], msg="the other one went")
        self.assertEqual(failed, ["agentsd-2026-10-01.log"], msg="the stuck one is reported")

    def test_a_name_with_a_non_ascii_digit_is_not_ours_and_stays(self) -> None:
        """A digit of another script is not a date digit; only ASCII digits are."""
        arabic = "agentsd-\u0662\u0660\u0662\u0666-10-01.log"
        make(self.folder / arabic, OLD)
        make(self.folder / "runs" / R1 / "run.\u0661.log", OLD)
        self.assertEqual(self.apply(), ([], []), msg="nothing removed")
        self.assertEqual(len(list(self.folder.iterdir())), 2, msg="both entries stay")

    def test_a_run_folder_that_cannot_be_removed_for_another_reason_is_reported(self) -> None:
        """Only a folder that is not empty or already gone is the intent; any other error counts."""
        make(self.folder / "runs" / R1 / "run.log", OLD)
        real_rmdir = Path.rmdir

        def rmdir(path: Path) -> None:
            if path.name == R1:
                message = "denied"
                raise PermissionError(message)
            real_rmdir(path)

        with mock.patch.object(Path, "rmdir", rmdir):
            removed, failed = self.apply()
        self.assertEqual(removed, [f"runs/{R1}/run.log"], msg="the file went")
        self.assertEqual(failed, [f"runs/{R1}"], msg="the folder error is reported")

    def test_a_log_folder_that_does_not_exist_is_nothing_to_do_and_is_not_created(self) -> None:
        """A fresh account."""
        missing = self.root / "never"
        report = apply_retention(str(missing), older_than(30))
        self.assertEqual((report.removed, report.failed), ((), ()), msg="empty report")
        self.assertFalse(missing.exists(), msg="nothing was created")

    def test_the_files_of_a_run_that_is_kept_survive_however_old(self) -> None:
        """A run that is not over, or is in quarantine, needs its log until it is resolved."""
        make(self.folder / "runs" / HELD / "run.log", OLD)
        make(self.folder / "runs" / GONE / "run.log", OLD)
        removed, failed = self.apply(kept=frozenset({HELD}))
        self.assertEqual(removed, [f"runs/{GONE}/run.log"], msg="only the unkept run is removed")
        self.assertEqual(failed, [], msg="nothing failed")
        self.assertTrue((self.folder / "runs" / HELD / "run.log").exists(), msg="held stays")

    def test_when_the_kept_runs_are_not_known_no_run_file_is_removed(self) -> None:
        """A store that cannot be read must never turn into a deletion; daily files still go."""
        make(self.folder / "runs" / R1 / "run.log", OLD)
        make(self.folder / "agentsd-2026-10-01.log", OLD)
        removed, _failed = self.apply(kept=None)
        self.assertEqual(removed, ["agentsd-2026-10-01.log"], msg="only the daily file goes")


class SeenStateTests(unittest.TestCase):
    """The decision is taken on the state of each file, and only that state is removed."""

    def setUp(self) -> None:
        """Make an empty log folder."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)

    def test_every_candidate_is_named_with_its_state_also_one_that_is_held(self) -> None:
        """What is not named would lose its first sighting."""
        make(self.folder / "agentsd-2026-10-01.log", OLD, "four")
        held = make(self.folder / "runs" / HELD / "run.log", OLD)
        named: list[FileState] = []

        def expiry(states: Sequence[FileState]) -> Callable[[FileState], bool]:
            named.extend(states)
            return lambda _state: True

        apply_retention(str(self.folder), expiry, frozenset({HELD}))
        self.assertEqual(
            sorted((state.path, state.size) for state in named),
            [("agentsd-2026-10-01.log", 4), (f"runs/{HELD}/run.log", 2)],
            msg="both, with their sizes",
        )
        self.assertTrue(held.exists(), msg="named but not removed")

    def test_the_log_folder_itself_stays_also_inside_a_folder_named_runs(self) -> None:
        """Only the folder of a run goes with its last file."""
        folder = self.folder / "runs" / "logs"
        make(folder / "agentsd-2026-10-01.log", OLD)
        apply_retention(str(folder), lambda _states: lambda _state: True)
        self.assertTrue(folder.is_dir(), msg="kept")

    def test_a_file_that_changed_after_it_was_looked_at_stays(self) -> None:
        """Written again between the decision and the removal."""
        path = make(self.folder / "agentsd-2026-10-01.log", OLD)

        def change(_state: FileState) -> bool:
            path.write_text("another record\n", encoding="utf-8")
            return True

        report = apply_retention(str(self.folder), lambda _states: change)
        self.assertEqual((report.removed, report.failed), ((), ()), msg="nothing")
        self.assertTrue(path.exists(), msg="kept")


if __name__ == "__main__":
    unittest.main()
