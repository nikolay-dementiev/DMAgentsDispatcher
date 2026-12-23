"""Removing a run's worktree touches its own record and no other, against real Git."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agents_dispatcher.adapters.system.git_workspace import GitWorkspace
from agents_dispatcher.adapters.system.kept_sandbox import KeptSandbox
from agents_dispatcher.application.errors import WorkspaceError
from agents_dispatcher.application.ports import HeldRun, PreparedWorkspace
from agents_dispatcher.domain.routing import TaskMode
from agents_dispatcher.domain.run import RunState
from tests.support.git_repo import git, make_repo
from tests.support.process_kit import plain_starter
from tests.support.run_spies import RUN_ID


class OwnRecordCase(unittest.TestCase):
    """A repository where the user has a worktree of their own that is away for a while."""

    def setUp(self) -> None:
        """Make the user's worktree, move it away, and reach the run area through a link."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.repo = make_repo(self.root / "repo")
        self.mine = self.root / "mine"
        git(self.repo, "worktree", "add", "-q", "--detach", str(self.mine))
        self.mine.rename(self.root / "away")
        (self.root / "real").mkdir()
        (self.root / "link").symlink_to(self.root / "real")
        self.run_area = self.root / "link" / "runs"
        self.workspace = GitWorkspace(str(self.run_area), plain_starter())

    def records(self) -> list[str]:
        """Return the folders of the worktrees the repository lists, the main one aside."""
        listed = git(Path(self.repo), "worktree", "list", "--porcelain")
        lines = [line.split(" ", 1) for line in str(listed).splitlines()]
        return [Path(value).name for key, *rest in lines if key == "worktree" for value in rest][1:]

    def assert_only_the_users_record_is_left(self) -> None:
        """Assert that the run has no record and the user's worktree works again once back."""
        self.assertEqual(self.records(), ["mine"], msg="records")
        (self.root / "away").rename(self.mine)
        git(self.mine, "status", "--porcelain")

    def prepare_that_fails_after_the_worktree(self) -> None:
        """Make the Git call that follows `worktree add` fail."""
        tool = self.workspace._git  # noqa: SLF001 - the one call that fails is inside the adapter
        real = tool.run

        def run(folder: str, *args: str, **options: object) -> object:
            if "--git-dir" in args:
                message = "rev-parse failed"
                raise WorkspaceError(message)
            return real(folder, *args, **options)  # type: ignore[arg-type]

        with mock.patch.object(tool, "run", run), self.assertRaises(WorkspaceError):
            self.workspace.prepare(self.repo, RUN_ID)

    def kept(self, prepared: PreparedWorkspace) -> HeldRun:
        """Return the record of a held run over `prepared`."""
        return HeldRun(
            run_id=RUN_ID,
            state=RunState.QUARANTINED,
            repo=self.repo,
            base_commit=prepared.base_commit,
            mode=TaskMode.WRITE,
            released_at=None,
            absence_verified_at=None,
        )


class RetireTests(OwnRecordCase):
    """After a run."""

    def test_retiring_a_run_leaves_the_users_other_worktree(self) -> None:
        """Its folder is away at that moment, and it is not ours."""
        prepared = self.workspace.prepare(self.repo, RUN_ID)
        self.workspace.retire(prepared, keep_sandbox=False)
        self.assert_only_the_users_record_is_left()

    def test_retiring_a_run_whose_folder_was_removed_before_takes_its_record(self) -> None:
        """The record alone is left to remove."""
        prepared = self.workspace.prepare(self.repo, RUN_ID)
        shutil.rmtree(prepared.sandbox_dir)
        self.workspace.retire(prepared, keep_sandbox=False)
        self.assert_only_the_users_record_is_left()

    def test_a_record_that_is_already_gone_is_not_an_error(self) -> None:
        """Somebody else removed it."""
        prepared = self.workspace.prepare(self.repo, RUN_ID)
        git(self.repo, "worktree", "remove", "--force", prepared.worktree_dir)
        self.workspace.retire(prepared, keep_sandbox=False)
        self.assert_only_the_users_record_is_left()


class FailedPrepareTests(OwnRecordCase):
    """A preparation that did not finish."""

    def test_undoing_a_prepare_leaves_the_users_other_worktree(self) -> None:
        """Only what this prepare made is removed."""
        self.prepare_that_fails_after_the_worktree()
        self.assert_only_the_users_record_is_left()


class KeptSandboxRemovalTests(OwnRecordCase):
    """A held run that is resolved later, by another instance."""

    def remove(self, held: HeldRun) -> None:
        """Remove it as a resolve does."""
        KeptSandbox(str(self.run_area), plain_starter()).remove(held)

    def test_removing_a_kept_sandbox_leaves_the_users_other_worktree(self) -> None:
        """The same rule on this path."""
        prepared = self.workspace.prepare(self.repo, RUN_ID)
        self.remove(self.kept(prepared))
        self.assert_only_the_users_record_is_left()

    def test_a_kept_sandbox_removed_by_hand_still_loses_its_record(self) -> None:
        """The folder is gone before the resolve."""
        prepared = self.workspace.prepare(self.repo, RUN_ID)
        shutil.rmtree(prepared.sandbox_dir)
        self.remove(self.kept(prepared))
        self.assert_only_the_users_record_is_left()


if __name__ == "__main__":
    unittest.main()
