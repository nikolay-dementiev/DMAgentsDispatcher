"""Removing from disk: the run's own folder and record, its lock, and the inspector's scratch."""

import shutil
import tempfile
import unittest
from pathlib import Path

from agents_dispatcher.adapters.system.git_workspace import GitWorkspace
from agents_dispatcher.adapters.system.run_folder_remover import DiskFolderRemover
from agents_dispatcher.adapters.system.run_owner_lock import FileRunOwners
from agents_dispatcher.application.errors import WorkspaceError
from agents_dispatcher.domain.run import RunId
from tests.support.git_repo import git, make_repo
from tests.support.process_kit import plain_starter
from tests.support.run_spies import RUN_ID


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

    def remover(self) -> DiskFolderRemover:
        """Build the remover."""

        def repo_of(_run_id: RunId) -> str:
            return self.repository

        return DiskFolderRemover(str(self.run_area), plain_starter(), repo_of, self.owners)

    def records(self) -> int:
        """Count the worktrees the repository lists beside the main one."""
        listed = str(git(Path(self.repo), "worktree", "list", "--porcelain"))
        return listed.count("\nworktree ")


class FolderTests(RemoverCase):
    """A run folder."""

    def test_the_folder_its_record_and_its_lock_go(self) -> None:
        """The user's own record stays."""
        self.assertEqual(self.records(), 2, msg="theirs and ours")
        self.assertTrue(self.remover().remove_folder(RUN_ID), msg="done")
        self.assertFalse(self.sandbox.exists(), msg="folder")
        self.assertFalse(self.lock.exists(), msg="lock")
        self.assertEqual(self.records(), 1, msg="theirs only")

    def test_a_run_a_process_holds_is_left_as_it_is(self) -> None:
        """A supervisor still cleaning up."""
        ownership = self.owners.hold(RUN_ID)
        self.addCleanup(ownership.release)
        self.assertFalse(self.remover().remove_folder(RUN_ID), msg="held")
        self.assertTrue(self.sandbox.exists(), msg="folder")
        self.assertTrue(self.lock.exists(), msg="lock")

    def test_without_the_repository_the_folder_stays_and_is_named(self) -> None:
        """Tried again at the next cleanup."""
        self.repository = str(self.root / "gone")
        with self.assertRaisesRegex(WorkspaceError, "is not there", msg="named"):
            self.remover().remove_folder(RUN_ID)
        self.assertTrue(self.sandbox.exists(), msg="folder")
        self.assertTrue(self.remover_is_free(), msg="the lock was let go")

    def remover_is_free(self) -> bool:
        """Say whether nobody holds the run."""
        return not self.owners.owner_alive(RUN_ID)


class LeftoverTests(RemoverCase):
    """The folder went and the record stayed."""

    def test_the_record_and_the_lock_of_a_folder_that_is_gone_go(self) -> None:
        """Also when the removal before stopped between the two."""
        shutil.rmtree(self.sandbox)
        self.assertEqual(self.records(), 2, msg="the record stayed")
        self.assertTrue(self.remover().remove_folder(RUN_ID), msg="done")
        self.assertEqual(self.records(), 1, msg="theirs only")
        self.assertFalse(self.lock.exists(), msg="lock")

    def test_a_run_area_that_cannot_be_searched_is_not_reported_as_removed(self) -> None:
        """Not seeing the folder is not the folder being gone."""
        self.run_area.chmod(0o600)
        self.addCleanup(self.run_area.chmod, 0o700)
        with self.assertRaises((WorkspaceError, OSError), msg="said"):
            self.remover().remove_folder(RUN_ID)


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


if __name__ == "__main__":
    unittest.main()
