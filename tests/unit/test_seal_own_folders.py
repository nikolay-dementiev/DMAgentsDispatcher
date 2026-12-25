"""Nothing is sealed from a sandbox or worktree that is not the folder the run got."""

import shutil
import unittest
from pathlib import Path

from agents_dispatcher.application.errors import WorkspaceError
from tests.support.git_repo import git
from tests.support.run_spies import RUN_ID
from tests.unit.test_own_worktree_only import OwnRecordCase


class SealTests(OwnRecordCase):
    """The same instance that prepared the run."""

    def setUp(self) -> None:
        """Prepare a run and a folder of files the worker may not read."""
        super().setUp()
        self.prepared = self.workspace.prepare(self.repo, RUN_ID)
        self.secret = self.root / "secret"
        self.secret.mkdir()
        (self.secret / "token.txt").write_text("hunter2", encoding="utf-8")

    def assert_nothing_is_sealed(self) -> None:
        """Assert the refusal and that no branch was made."""
        with self.assertRaisesRegex(WorkspaceError, "not a folder of this user"):
            self.workspace.seal(self.prepared)
        branches = git(Path(self.repo), "branch", "--list", RUN_ID.branch_name)
        self.assertEqual(branches, "", msg="no result branch")

    def test_a_link_as_the_worktree_is_not_sealed(self) -> None:
        """Its files would reach the result branch."""
        shutil.rmtree(self.prepared.worktree_dir)
        Path(self.prepared.worktree_dir).symlink_to(self.secret)
        self.assert_nothing_is_sealed()

    def test_a_link_as_the_sandbox_is_not_sealed(self) -> None:
        """Nor are the files of a `worktree` that the link leads to."""
        (self.secret / "worktree").mkdir()
        (self.secret / "worktree" / "token.txt").write_text("hunter2", encoding="utf-8")
        shutil.rmtree(self.prepared.sandbox_dir)
        Path(self.prepared.sandbox_dir).symlink_to(self.secret)
        self.assert_nothing_is_sealed()


if __name__ == "__main__":
    unittest.main()
