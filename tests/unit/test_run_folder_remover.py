"""Removing from disk: the run's own folder and record, its lock, and the inspector's scratch."""

import shutil
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path

from agents_dispatcher.adapters.system.git_workspace import GitWorkspace
from agents_dispatcher.adapters.system.run_folder_remover import DiskFolderRemover
from agents_dispatcher.adapters.system.run_owner_lock import FileRunOwners
from agents_dispatcher.application.errors import (
    ProcessStartError,
    WorkLogError,
    WorkspaceError,
)
from agents_dispatcher.application.ports import (
    PipedProcess,
    ProcessResult,
    ProcessSpec,
    ProcessStarter,
    StartedProcess,
)
from tests.support.git_repo import git, make_repo
from tests.support.process_kit import plain_starter
from tests.support.run_spies import RUN_ID


class Watching:
    """A starter that looks around before every process."""

    def __init__(self, look: Callable[[], None]) -> None:
        """Keep what to do before a process starts."""
        self._look = look
        self._real = plain_starter()

    def run(self, spec: ProcessSpec) -> ProcessResult:
        """Look, then run."""
        self._look()
        return self._real.run(spec)

    def start_piped(self, spec: ProcessSpec) -> PipedProcess:
        """Not looked at."""
        return self._real.start_piped(spec)

    def start_detached(self, spec: ProcessSpec) -> StartedProcess:
        """Not looked at."""
        return self._real.start_detached(spec)


class Refusing:
    """A starter under which no process starts."""

    def __init__(self, error: Exception) -> None:
        """Keep what every start ends with."""
        self._error = error

    def run(self, _spec: ProcessSpec) -> ProcessResult:
        """Refuse."""
        raise self._error

    def start_piped(self, _spec: ProcessSpec) -> PipedProcess:
        """Refuse."""
        raise self._error

    def start_detached(self, _spec: ProcessSpec) -> StartedProcess:
        """Refuse."""
        raise self._error


class RemoverCase(unittest.TestCase):
    """A repository with one prepared run, and a worktree of the user's that is away."""

    def setUp(self) -> None:
        """Prepare the run for real."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.repo = make_repo(self.root / "repo")
        self.mine = self.root / "mine"
        git(self.repo, "worktree", "add", "-q", "--detach", str(self.mine))
        self.mine.rename(self.root / "away")
        self.run_area = self.root / "runs"
        GitWorkspace(str(self.run_area), plain_starter()).prepare(self.repo, RUN_ID)
        self.sandbox = self.run_area / RUN_ID.sandbox_name
        self.owners = FileRunOwners(str(self.root / "control"), hold_retry_s=0.1)
        self.owners.hold(RUN_ID).release()
        self.lock = self.root / "control" / "locks" / f"{RUN_ID.value}.lock"
        self.repository = str(self.repo)

    def remover(self, starter: ProcessStarter | None = None) -> DiskFolderRemover:
        """Build the remover."""
        return DiskFolderRemover(str(self.run_area), starter or plain_starter(), self.owners)

    def remove(self, starter: ProcessStarter | None = None) -> bool:
        """Remove the run's folder; its repository is the one the case names."""
        return self.remover(starter).remove_folder(RUN_ID, self.repository)

    def records(self) -> int:
        """Count the worktrees the repository lists beside the main one."""
        listed = str(git(Path(self.repo), "worktree", "list", "--porcelain"))
        return listed.count("\nworktree ")


class FolderTests(RemoverCase):
    """A run folder."""

    def test_the_folder_its_record_and_its_lock_go(self) -> None:
        """The user's own record stays."""
        self.assertEqual(self.records(), 2, msg="theirs and ours")
        self.assertTrue(self.remove(), msg="done")
        self.assertFalse(self.sandbox.exists(), msg="folder")
        self.assertFalse(self.lock.exists(), msg="lock")
        self.assertEqual(self.records(), 1, msg="theirs only")

    def test_a_run_a_process_holds_is_left_as_it_is(self) -> None:
        """A supervisor still cleaning up."""
        ownership = self.owners.hold(RUN_ID)
        self.addCleanup(ownership.release)
        self.assertFalse(self.remove(), msg="held")
        self.assertTrue(self.sandbox.exists(), msg="folder")
        self.assertTrue(self.lock.exists(), msg="lock")

    def test_the_run_is_held_while_it_is_removed(self) -> None:
        """No supervisor and no second cleanup can take it in between."""
        other = FileRunOwners(str(self.root / "control"))
        held: list[bool] = []

        def look() -> None:
            held.append(other.owner_alive(RUN_ID))

        self.assertTrue(self.remove(Watching(look)), msg="done")
        self.assertTrue(held and all(held), msg="held at every Git call")

    def test_a_link_in_place_of_the_folder_is_refused(self) -> None:
        """Nothing behind it goes."""
        shutil.rmtree(self.sandbox)
        self.sandbox.symlink_to(self.root / "away")
        with self.assertRaisesRegex(WorkspaceError, "is a link", msg="refused"):
            self.remove()
        self.assertTrue((self.root / "away" / ".git").exists(), msg="untouched")
        self.assertTrue(self.lock.exists(), msg="kept")


class NoRepositoryTests(RemoverCase):
    """The folder needs neither the repository nor Git."""

    def gone(self) -> None:
        """Check that the folder and the lock went."""
        self.assertTrue(self.remove(), msg="done")
        self.assertFalse(self.sandbox.exists(), msg="folder")
        self.assertFalse(self.lock.exists(), msg="lock")

    def test_a_deleted_repository(self) -> None:
        """Nobody waits for it."""
        shutil.rmtree(self.repo)
        self.gone()

    def test_a_moved_repository(self) -> None:
        """Its record is left to Git, which drops one whose folder is gone."""
        moved = self.root / "moved"
        Path(self.repo).rename(moved)
        self.gone()
        listed = str(git(moved, "worktree", "list", "--porcelain"))
        self.assertIn(RUN_ID.sandbox_name, listed, msg="left")

    def test_a_folder_that_is_no_longer_a_repository(self) -> None:
        """Its `.git` went."""
        shutil.rmtree(Path(self.repo) / ".git")
        self.gone()


class GitRefusesTests(RemoverCase):
    """The repository is there and Git will not use it: that is not a repository that is gone."""

    def refused(self) -> None:
        """Check that the folder went, and that the run can still be found."""
        with self.assertRaisesRegex(WorkspaceError, "the folder is gone", msg="said"):
            self.remove()
        self.assertFalse(self.sandbox.exists(), msg="folder")
        self.assertTrue(self.lock.exists(), msg="found by the next cleanup")

    def test_a_config_git_cannot_read(self) -> None:
        """Every call ends with an error."""
        (Path(self.repo) / ".git" / "config").write_text("[broken", encoding="utf-8")
        self.refused()

    def test_a_repository_that_may_not_be_read(self) -> None:
        """A permission, not an absence."""
        inside = Path(self.repo) / ".git"
        inside.chmod(0)
        self.addCleanup(inside.chmod, 0o700)
        self.refused()

    def test_a_run_started_in_a_subfolder_of_the_repository(self) -> None:
        """Its repository is the one above; the record goes."""
        sub = Path(self.repo) / "sub"
        sub.mkdir()
        self.assertTrue(self.remover().remove_folder(RUN_ID, str(sub)), msg="done")
        self.assertEqual(self.records(), 1, msg="theirs only")


class GitFailsTests(RemoverCase):
    """Git or the work log fails after the folder is gone."""

    def test_the_bytes_are_gone_and_the_rest_is_named_and_finished_later(self) -> None:
        """No process may start: a refusal of the starter, or a work log that cannot be written."""
        for error in (ProcessStartError("refused"), WorkLogError("the log is full")):
            with self.subTest(error=type(error).__name__):
                with self.assertRaisesRegex(
                    WorkspaceError, "the folder is gone.*lock file.*left", msg="said"
                ):
                    self.remove(Refusing(error))
                self.assertFalse(self.sandbox.exists(), msg="folder")
                self.assertTrue(self.lock.exists(), msg="found by the next cleanup")
                self.assertFalse(self.owners.owner_alive(RUN_ID), msg="let go")
        self.assertTrue(self.remove(), msg="finished")
        self.assertEqual(self.records(), 1, msg="theirs only")
        self.assertFalse(self.lock.exists(), msg="lock")


class LeftoverTests(RemoverCase):
    """The folder went and the record stayed."""

    def test_the_record_and_the_lock_of_a_folder_that_is_gone_go(self) -> None:
        """Also when the removal before stopped between the two."""
        shutil.rmtree(self.sandbox)
        self.assertEqual(self.records(), 2, msg="the record stayed")
        self.assertTrue(self.remove(), msg="done")
        self.assertEqual(self.records(), 1, msg="theirs only")
        self.assertFalse(self.lock.exists(), msg="lock")

    def test_a_run_area_that_cannot_be_searched_is_not_reported_as_removed(self) -> None:
        """Not seeing the folder is not the folder being gone."""
        self.run_area.chmod(0o600)
        self.addCleanup(self.run_area.chmod, 0o700)
        with self.assertRaises((WorkspaceError, OSError), msg="said"):
            self.remove()


class ScratchTests(RemoverCase):
    """What the login inspector left."""

    def test_only_a_scratch_folder_of_the_inspector_goes(self) -> None:
        """Another place, another name or a link is refused."""
        inside = self.run_area / "inspect"
        scratch = inside / "inspect-abc"
        (scratch / "home").mkdir(parents=True)
        (inside / "inspect-link").symlink_to(self.mine.parent)
        self.remover().remove_scratch(str(scratch))
        self.assertFalse(scratch.exists(), msg="gone")
        for refused in (inside / "inspect-link", inside / "notes", self.root / "inspect-x", inside):
            with self.subTest(path=refused), self.assertRaises(WorkspaceError, msg="refused"):
                self.remover().remove_scratch(str(refused))
        self.assertTrue((self.root / "away").exists(), msg="nothing behind the link went")

    def test_an_inspector_folder_that_is_a_link_is_refused(self) -> None:
        """What it leads to is not ours."""
        elsewhere = self.root / "elsewhere"
        (elsewhere / "inspect-abc").mkdir(parents=True)
        (self.run_area / "inspect").symlink_to(elsewhere)
        with self.assertRaises(WorkspaceError, msg="refused"):
            self.remover().remove_scratch(str(self.run_area / "inspect" / "inspect-abc"))
        self.assertTrue((elsewhere / "inspect-abc").exists(), msg="untouched")


if __name__ == "__main__":
    unittest.main()
