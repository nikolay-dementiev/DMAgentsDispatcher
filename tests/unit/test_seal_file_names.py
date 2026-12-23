"""The names the worker gives its files are taken literally when they are sealed."""

import unittest
from pathlib import Path

from tests.support.git_repo import git
from tests.support.run_spies import RUN_ID
from tests.unit.test_git_workspace import WorkspaceCase


def quoted(path: Path) -> str:
    """Write a path the way Git quotes one, with no slash of its own."""
    return '"' + str(path).replace("/", "\\057") + '"'


class SealFileNameTests(WorkspaceCase):
    """A name that reads as a quoted path to somewhere else."""

    def test_a_quoted_name_does_not_bring_another_file_into_the_result(self) -> None:
        """What is committed under the name is what the file of that name holds."""
        secret = self.root / "secret.txt"
        secret.write_text("hunter2", encoding="utf-8")
        for name in (quoted(secret), '"not closed', '"plain"'):
            with self.subTest(name=name):
                prepared = self.workspace.prepare(self.repo, RUN_ID)
                self.addCleanup(git, Path(self.repo), "worktree", "prune")
                (Path(prepared.worktree_dir) / name).write_text("own text", encoding="utf-8")
                result = self.workspace.seal(prepared)
                if result.branch is None:
                    self.fail("the file alone makes a commit")
                held = git(Path(self.repo), "ls-tree", "-r", "-z", result.branch).split("\0")
                self.workspace.retire(prepared, keep_sandbox=False)
                blobs = {line.split("\t", 1)[1]: line.split()[2] for line in held if line}
                said = git(Path(self.repo), "cat-file", "-p", blobs[name]).strip()
                git(Path(self.repo), "branch", "-D", result.branch)
                self.assertEqual(said, "own text", msg="the file's own bytes")


if __name__ == "__main__":
    unittest.main()
