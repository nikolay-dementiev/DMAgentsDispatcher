"""The look at the store, the run area and the log folder: everything named, nothing changed."""

import shutil
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from agents_dispatcher.adapters.system.sqlite_run_store import SqliteRunStore
from agents_dispatcher.adapters.system.sqlite_sightings import AccountClock
from agents_dispatcher.adapters.system.storage_inventory import DiskStorageInventory, Places
from agents_dispatcher.adapters.system.work_log_retention import file_state
from agents_dispatcher.application.errors import RunStoreError
from agents_dispatcher.application.ports import AcceptedRun, FinishRecord, ProcessIdentity
from agents_dispatcher.application.storage_report import FoundFile, Inventory
from agents_dispatcher.domain.retention import Sighting
from agents_dispatcher.domain.routing import RunRouting, TaskMode
from agents_dispatcher.domain.run import Limits, RunId, RunState, Survivor, TerminalReason

ENDED = RunId("3f2b8c1e-5d4a-4b7e-9c3a-1f2e3d4c5b6a")
LIVE = RunId("9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d")
RECORD = FinishRecord(TerminalReason.COMPLETED, "branch", 1, None, 0, 1.0, "report")


def accepted(run_id: RunId) -> AcceptedRun:
    """Return a run as `start` records it."""
    routing = RunRouting("implement", TaskMode.WRITE, "anthropic", None, None, ())
    return AcceptedRun(run_id, "/work/repo", "task", Limits(60.0, 1024), routing)


class InventoryCase(unittest.TestCase):
    """One ended run with a folder, one live run, a stray folder and log files."""

    def setUp(self) -> None:
        """Lay out the three places."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.places = Places(
            store=str(self.root / "runs.sqlite3"),
            run_area=str(self.root / "runs"),
            logs=str(self.root / "logs"),
        )
        store = SqliteRunStore(
            self.places.store,
            epoch_s=lambda: 1000.0,
            busy_s=2.0,
            account_clock=AccountClock(lambda: Sighting(1000.0, "boot", 5.0), 3600.0),
        )
        for run_id in (ENDED, LIVE):
            store.accept(accepted(run_id))
        store.finish(ENDED, RECORD)
        self.write(f"runs/{ENDED.sandbox_name}/logs/out.txt", "raw")
        self.write(f"runs/{ENDED.sandbox_name}/worktree/file", "work")
        self.write("runs/notes/keep", "mine")
        self.write("logs/agentsd-2026-01-01.log", "day")
        self.write(f"logs/runs/{LIVE.value}/run.log", "live")
        self.write(f"logs/runs/{ENDED.value}/run.log", "ended")
        self.write("logs/foreign.txt", "not ours")
        self.write("logs/runs/mine/run.log", "not ours")

    def write(self, name: str, text: str) -> None:
        """Write a file below the root."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def state(self) -> dict[str, tuple[int, int]]:
        """Return every entry below the root with its size and time of last change."""
        return {
            str(path): (path.lstat().st_size, path.lstat().st_mtime_ns)
            for path in sorted(self.root.rglob("*"))
        }

    def take(self) -> Inventory:
        """Return what the look finds."""
        return DiskStorageInventory(self.places, busy_s=2.0).take()


class FoundTests(InventoryCase):
    """What is named."""

    def test_runs_with_their_facts_and_sizes(self) -> None:
        """The folder and what of it is diagnostics."""
        found = self.take()
        runs = {run.run_id: run for run in found.runs}
        ended = runs[ENDED]
        self.assertEqual(ended.facts.state, RunState.TERMINAL, msg="state")
        self.assertEqual(ended.facts.result_branch, "branch", msg="branch")
        self.assertTrue(ended.facts.folder_present, msg="folder")
        self.assertGreater(ended.folder_bytes, ended.diagnostics_bytes or 0, msg="sizes")
        self.assertEqual(ended.text_bytes, len("task") + len("report"), msg="text")
        self.assertIsNone(runs[LIVE].folder, msg="no folder")
        self.assertEqual(len(found.seen), 1, msg="sightings")

    def test_what_no_run_made(self) -> None:
        """A folder of another name in the run area."""
        found = self.take()
        self.assertEqual([Path(item.path).name for item in found.unknown], ["notes"], msg="named")

    def test_the_log_files_and_which_are_held(self) -> None:
        """Only names the writers make; the log of a run that is not over is held."""
        found = self.take()
        held = {
            str(Path(file.path).relative_to(self.places.logs)): file.held for file in found.files
        }
        self.assertEqual(
            held,
            {
                "agentsd-2026-01-01.log": False,
                f"runs/{ENDED.value}/run.log": False,
                f"runs/{LIVE.value}/run.log": True,
            },
            msg="logs",
        )

    def test_looking_changes_nothing(self) -> None:
        """No file, no row, no time of change."""
        before = self.state()
        self.take()
        self.assertEqual(self.state(), before, msg="untouched")


class LookAgainTests(InventoryCase):
    """What the removal asks for just before it removes."""

    def look(self) -> DiskStorageInventory:
        """Build the look."""
        return DiskStorageInventory(self.places, busy_s=2.0)

    def test_one_run_as_it_is_now(self) -> None:
        """A folder that went since the list is seen as gone."""
        found, unread = self.look().take_run(ENDED)
        assert found is not None  # noqa: S101 - narrows the type for mypy
        self.assertIsNotNone(found.folder, msg="there")
        self.assertEqual(unread, (), msg="all read")
        listed = next(run for run in self.look().take().runs if run.run_id == ENDED)
        self.assertEqual(found, listed, msg="the same as the list")
        self.assertTrue(found.repo, msg="with its repository")
        shutil.rmtree(found.folder or "")
        again, _ = self.look().take_run(ENDED)
        self.assertIsNone(again.folder if again else "no run", msg="gone")

    def test_what_it_cannot_read_is_named(self) -> None:
        """Not left out of the size without a word."""
        found, _ = self.look().take_run(ENDED)
        assert found is not None and found.folder is not None  # noqa: S101 - for mypy
        closed = Path(found.folder) / "closed"
        closed.mkdir()
        closed.chmod(0)
        self.addCleanup(closed.chmod, 0o700)
        _, unread = self.look().take_run(ENDED)
        self.assertEqual([path for path, _ in unread], [str(closed)], msg="named")

    def test_a_lock_without_a_folder_is_a_leftover(self) -> None:
        """A run with its folder is not one, and neither is a run without a lock."""
        for run_id in (ENDED, LIVE):
            self.write(f"control/locks/{run_id.value}.lock", "")
        places = replace(self.places, locks=str(self.root / "control" / "locks"))
        found = DiskStorageInventory(places, busy_s=2.0).take()
        leftovers = {run.run_id: run.leftovers for run in found.runs}
        self.assertEqual(leftovers, {ENDED: False, LIVE: True}, msg="only without a folder")
        self.assertFalse(any(run.leftovers for run in self.take().runs), msg="without locks")

    def test_a_run_without_a_row(self) -> None:
        """Nothing to look at."""
        missing = RunId("1a2b3c4d-5e6f-4a1b-8c2d-3e4f5a6b7c8d")
        self.assertIsNone(self.look().take_run(missing)[0], msg="none")

    def test_the_scratch_the_inspector_left(self) -> None:
        """Its own folders only; neither a link nor another name."""
        self.write("runs/inspect/inspect-a/home/file", "x")
        self.write("runs/inspect/notes", "mine")
        (self.root / "runs" / "inspect" / "inspect-link").symlink_to(self.root / "logs")
        found = self.take()
        self.assertEqual([Path(item.path).name for item in found.scratch], ["inspect-a"], msg="one")


class PreviewAgreesWithThePassTests(InventoryCase):
    """What the preview calls removable is what the pass would remove."""

    def store(self) -> SqliteRunStore:
        """Open the store of the account."""
        clock = AccountClock(lambda: Sighting(1000.0, "boot", 5.0), 3600.0)
        return SqliteRunStore(
            self.places.store, epoch_s=lambda: 1000.0, busy_s=2.0, account_clock=clock
        )

    def log(self, name: str) -> FoundFile:
        """Return what the look says of one log file."""
        (found,) = [file for file in self.take().files if file.path.endswith(name)]
        return found

    def test_a_released_run_holds_its_log_until_it_is_shown_gone(self) -> None:
        """A later look at its processes reads that log."""
        store = self.store()
        would_be = FinishRecord(TerminalReason.FAILED, None, 0, None, 1, 1.0, "failed")
        store.claim(LIVE, ProcessIdentity(pgid=4321, start_time_s=55.5))
        store.set_state(LIVE, RunState.FINALIZING)
        store.quarantine(
            LIVE, would_be, (Survivor(pid=901, start_time=1234.5, sources=("group",)),)
        )
        store.release(LIVE, would_be, note="by hand", released_at=1000.0)
        self.assertTrue(self.log(f"{LIVE.value}/run.log").held, msg="held after the release")
        store.mark_verified(LIVE, verified_at=1000.0)
        self.assertFalse(self.log(f"{LIVE.value}/run.log").held, msg="free once shown gone")

    def test_a_log_file_that_changed_has_no_old_age(self) -> None:
        """Noted in one state, it is another file in the next."""
        path = self.root / "logs" / "agentsd-2026-01-01.log"
        relative = "agentsd-2026-01-01.log"
        store = self.store()
        store.note_logs([file_state(relative, path.stat())])
        self.assertIsNotNone(self.log(relative).first_seen, msg="as noted")
        self.write(f"logs/{relative}", "day and more")
        self.assertIsNone(self.log(relative).first_seen, msg="changed since")

    def test_the_scratch_of_the_login_inspector_is_not_listed(self) -> None:
        """It lies in the run area and is the SDK's own."""
        self.write("runs/inspect/scratch", "x")
        self.assertEqual(
            [Path(item.path).name for item in self.take().unknown],
            ["notes"],
            msg="only the foreign folder",
        )


class UnreadableTests(InventoryCase):
    """What cannot be read is named, and is neither gone nor empty."""

    def lock(self, path: Path) -> None:
        """Take every permission away, and give it back before the folder is removed."""
        path.chmod(0)
        self.addCleanup(path.chmod, 0o700)

    def test_a_folder_inside_a_run_does_not_hide_the_rest_of_its_size(self) -> None:
        """The diagnostics are never more than the folder that holds them."""
        closed = self.root / "runs" / ENDED.sandbox_name / "closed"
        closed.mkdir()
        self.lock(closed)
        found = self.take()
        run = next(run for run in found.runs if run.run_id == ENDED)
        self.assertGreater(run.diagnostics_bytes or 0, 0, msg="measured")
        self.assertGreater(run.folder_bytes, run.diagnostics_bytes or 0, msg="the rest counts")
        self.assertIn(str(closed), [path for path, _ in found.failed], msg="named")

    def test_a_run_folder_that_cannot_be_looked_at_is_not_taken_for_gone(self) -> None:
        """It may hold the only copy of a result."""
        self.lock(self.root / "runs")
        found = self.take()
        run = next(run for run in found.runs if run.run_id == ENDED)
        self.assertTrue(run.facts.folder_present, msg="doubt keeps")
        self.assertIsNone(run.diagnostics_bytes, msg="nothing claimed about its inside")
        self.assertTrue(found.failed, msg="named")


class NothingThereTests(InventoryCase):
    """An account that never ran, and a store of the previous version."""

    def test_no_store_and_no_folders(self) -> None:
        """Nothing is created."""
        empty = self.root / "empty"
        places = Places(str(empty / "runs.sqlite3"), str(empty / "runs"), str(empty / "logs"))
        found = DiskStorageInventory(places, busy_s=2.0).take()
        self.assertEqual(
            (found.runs, found.files, found.unknown, found.failed), ((), (), (), ()), msg="empty"
        )
        self.assertFalse(empty.exists(), msg="nothing created")

    def test_a_version_seven_store_is_read_without_migrating(self) -> None:
        """No sighting and no reason."""
        connection = sqlite3.connect(self.places.store, isolation_level=None)
        for statement in (
            "ALTER TABLE runs DROP COLUMN kept_reason",
            "DROP TABLE account_seen",
            "UPDATE schema_meta SET version = 7",
        ):
            connection.execute(statement)
        connection.close()
        found = self.take()
        self.assertEqual((len(found.runs), found.seen), (2, ()), msg="read")

    def test_a_store_that_cannot_be_read_is_an_error(self) -> None:
        """Without the rows every folder would be called unknown."""
        Path(self.places.store).write_bytes(b"not a database" * 100)
        with self.assertRaises(RunStoreError):
            self.take()


if __name__ == "__main__":
    unittest.main()
