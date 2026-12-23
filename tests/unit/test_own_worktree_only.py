"""Removing a run's worktree touches its own record and no other, against real Git."""

import shutil
import subprocess
import tempfile
import unittest
from contextlib import AbstractContextManager
from pathlib import Path
from unittest import mock

from agents_dispatcher.adapters.system.git_workspace import GitWorkspace
from agents_dispatcher.adapters.system.kept_sandbox import KeptSandbox
from agents_dispatcher.application.cleanup_notes import added_notes
from agents_dispatcher.application.errors import WorkspaceError
from agents_dispatcher.application.ports import HeldRun, PreparedWorkspace
from agents_dispatcher.domain.routing import TaskMode
from agents_dispatcher.domain.run import RunState
from tests.support.git_repo import git, make_repo
from tests.support.process_kit import plain_starter
from tests.support.run_spies import RUN_ID


def set_flag(flag: str, link: str) -> None:
    """Set a file flag on the link itself; the command, because `os` has it on macOS only."""
    subprocess.run(["/usr/bin/chflags", "-h", flag, link], check=True)  # noqa: S603 - fixed argv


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

    def test_a_repository_that_is_gone_leaves_nothing_to_remove(self) -> None:
        """Neither the sandbox nor the repository is there any more."""
        prepared = self.workspace.prepare(self.repo, RUN_ID)
        shutil.rmtree(prepared.sandbox_dir)
        held = self.kept(prepared)
        shutil.rmtree(self.repo)
        self.remove(held)
        self.assertFalse(Path(prepared.sandbox_dir).exists(), msg="and no error is raised")

    def test_a_kept_sandbox_removed_by_hand_still_loses_its_record(self) -> None:
        """The folder is gone before the resolve."""
        prepared = self.workspace.prepare(self.repo, RUN_ID)
        shutil.rmtree(prepared.sandbox_dir)
        self.remove(self.kept(prepared))
        self.assert_only_the_users_record_is_left()


class PlantedLinkTests(OwnRecordCase):
    """A worker may write in its sandbox, so it may leave a link to something of the user there."""

    def test_a_link_in_place_of_the_worktree_never_reaches_the_users_folder(self) -> None:
        """The sandbox cannot be removed, and what the link names must survive that."""
        prepared = self.workspace.prepare(self.repo, RUN_ID)
        (self.root / "away").rename(self.mine)
        (self.mine / "unsaved.txt").write_text("work\n", encoding="utf-8")
        shutil.rmtree(prepared.worktree_dir)
        Path(prepared.worktree_dir).symlink_to(self.mine)
        set_flag("uchg", prepared.worktree_dir)
        self.addCleanup(set_flag, "nouchg", prepared.worktree_dir)
        with self.assertRaises(OSError, msg="the removal that failed is told"):
            self.workspace.retire(prepared, keep_sandbox=False)
        self.assertEqual(
            (self.mine / "unsaved.txt").read_text(encoding="utf-8"), "work\n", msg="kept"
        )
        self.assertIn("mine", self.records(), msg="and so is its record")

    def link_the_sandbox_to_the_users_folder(self, *, away: bool) -> None:
        """Leave a link as the sandbox, naming a folder that holds a worktree called `worktree`."""
        theirs = self.root / "theirs"
        git(self.repo, "worktree", "add", "-q", "--detach", str(theirs / "worktree"))
        prepared = self.workspace.prepare(self.repo, RUN_ID)
        shutil.rmtree(prepared.sandbox_dir)
        Path(prepared.sandbox_dir).symlink_to(theirs)
        shutil.rmtree(theirs if away else theirs / "worktree")
        with self.assertRaises(WorkspaceError, msg="a link is not the run's sandbox"):
            self.workspace.retire(prepared, keep_sandbox=False)
        self.assertEqual(self.records().count("worktree"), 2, msg="both records stay")

    def test_a_link_as_the_sandbox_does_not_cost_the_user_a_record(self) -> None:
        """The linked folder is there."""
        self.link_the_sandbox_to_the_users_folder(away=False)

    def test_a_dangling_link_as_the_sandbox_does_not_cost_the_user_a_record(self) -> None:
        """The linked folder is away."""
        self.link_the_sandbox_to_the_users_folder(away=True)


class RelativeRecordTests(OwnRecordCase):
    """A repository that records its worktrees by relative paths."""

    def test_the_record_of_the_run_is_removed_there_too(self) -> None:
        """The path is relative to the record, not to the process."""
        git(self.repo, "config", "worktree.useRelativePaths", "true")
        prepared = self.workspace.prepare(self.repo, RUN_ID)
        self.workspace.retire(prepared, keep_sandbox=False)
        self.assert_only_the_users_record_is_left()


class UnremovableRecordTests(OwnRecordCase):
    """A record that cannot be removed is told."""

    def refuse_to_remove(self) -> AbstractContextManager[object]:
        """Make the removal of a record fail."""
        tool = self.workspace._git  # noqa: SLF001 - the one call that fails is inside the adapter
        real = tool.run

        def run(folder: str, *args: str, **options: object) -> object:
            if "remove" in args or "--git-dir" in args:
                message = f"{args[0]} failed"
                raise WorkspaceError(message)
            return real(folder, *args, **options)  # type: ignore[arg-type]

        return mock.patch.object(tool, "run", run)

    def test_retiring_raises_it(self) -> None:
        """The caller learns that the record is left."""
        prepared = self.workspace.prepare(self.repo, RUN_ID)
        with self.refuse_to_remove(), self.assertRaisesRegex(WorkspaceError, "worktree failed"):
            self.workspace.retire(prepared, keep_sandbox=False)

    def test_undoing_a_prepare_notes_it_on_the_first_error(self) -> None:
        """The first error stays the one raised."""
        with self.refuse_to_remove(), self.assertRaises(WorkspaceError) as caught:
            self.workspace.prepare(self.repo, RUN_ID)
        self.assertIn("rev-parse failed", str(caught.exception), msg="the first error")
        notes = " ".join(added_notes(caught.exception))
        self.assertIn("worktree failed", notes, msg="and the note")

    def test_a_repository_that_cannot_be_read_is_not_taken_for_a_removed_record(self) -> None:
        """The record may well be there."""
        prepared = self.workspace.prepare(self.repo, RUN_ID)
        shutil.rmtree(prepared.sandbox_dir)
        (Path(self.repo) / ".git" / "config").write_text("[broken\n", encoding="utf-8")
        with self.assertRaises(WorkspaceError, msg="told"):
            KeptSandbox(str(self.run_area), plain_starter()).remove(self.kept(prepared))


if __name__ == "__main__":
    unittest.main()
