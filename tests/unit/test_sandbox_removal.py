"""A sandbox is removed whatever the worker left on its own files, against real Git and files."""

import shutil
import stat
import subprocess
import unittest
from pathlib import Path
from typing import TYPE_CHECKING
from unittest import mock

from tests.support.run_spies import RUN_ID
from tests.unit.test_own_worktree_only import OwnRecordCase, set_flag

if TYPE_CHECKING:
    from agents_dispatcher.application.ports import PreparedWorkspace


def tool(*argv: str) -> None:
    """Run a system tool with a fixed argument list."""
    subprocess.run(argv, check=True)  # noqa: S603 - fixed argv


def listed(options: str, path: Path) -> str:
    """Return what `ls` says of `path`, flags and access list included."""
    argv = ["/bin/ls", options, str(path)]
    return subprocess.run(argv, check=True, capture_output=True, text=True).stdout  # noqa: S603


def deny(path: Path, rights: str) -> None:
    """Add an access list entry that denies `rights` to everyone."""
    tool("/bin/chmod", "+a", f"everyone deny {rights}", str(path))


class LeftoverCase(OwnRecordCase):
    """A prepared sandbox with a folder of the worker in it."""

    def setUp(self) -> None:
        """Prepare a run and fill a folder in it."""
        super().setUp()
        self.addCleanup(self.open_everything)
        self.prepared: PreparedWorkspace = self.workspace.prepare(self.repo, RUN_ID)
        self.sandbox = Path(self.prepared.sandbox_dir)
        self.left = self.sandbox / "left"
        (self.left / "pkg").mkdir(parents=True)
        (self.left / "pkg" / "file").write_text("x", encoding="utf-8")

    def open_everything(self) -> None:
        """Undo what the test set, so that the temporary folder can go.

        Twice, since an access list, a flag and a mode each stop the tool that would undo another.
        """
        root = str(self.root)
        for _ in range(2):
            for argv in (
                ("/bin/chmod", "-R", "-N", root),
                ("/usr/bin/chflags", "-R", "nouchg,nouappnd", root),
                ("/bin/chmod", "-R", "u+rwx", root),
            ):
                subprocess.run(argv, check=False, capture_output=True)  # noqa: S603 - fixed argv

    def assert_removed(self) -> None:
        """Retire the run and expect neither folder nor record."""
        self.workspace.retire(self.prepared, keep_sandbox=False)
        self.assertFalse(self.sandbox.exists(), msg="the sandbox is gone")
        self.assert_only_the_users_record_is_left()


class WorkerLeftoverTests(LeftoverCase):
    """Modes, flags and access lists on the worker's own files do not keep the sandbox."""

    def test_a_folder_without_write_permission(self) -> None:
        """What the Go module cache leaves."""
        (self.left / "pkg").chmod(0o555)
        self.left.chmod(0o555)
        self.assert_removed()

    def test_a_folder_with_no_permission_at_all(self) -> None:
        """It cannot even be listed."""
        (self.left / "pkg").chmod(0)
        self.assert_removed()

    def test_an_immutable_file(self) -> None:
        """The `uchg` flag stops the removal of the file."""
        set_flag("uchg", str(self.left / "pkg" / "file"))
        self.assert_removed()

    def test_an_immutable_folder(self) -> None:
        """The `uchg` flag stops the removal of its entries."""
        set_flag("uchg", str(self.left / "pkg"))
        self.assert_removed()

    def test_an_access_list_that_keeps_the_entries(self) -> None:
        """`delete_child` denied on the folder and `delete` on the file."""
        deny(self.left / "pkg" / "file", "delete")
        deny(self.left / "pkg", "delete_child")
        self.assert_removed()

    def test_an_access_list_that_hides_the_entries(self) -> None:
        """The folder cannot be listed."""
        deny(self.left / "pkg", "list,search")
        self.assert_removed()

    def test_an_immutable_file_with_an_access_list(self) -> None:
        """The list cannot be taken off while the flag is set."""
        file = self.left / "pkg" / "file"
        deny(file, "delete")
        set_flag("uchg", str(file))
        self.assertIn("deny delete", listed("-le", file), msg="the list is there")
        self.assert_removed()

    def test_two_names_of_one_immutable_file_of_the_worker(self) -> None:
        """A hard link inside the sandbox is the worker's own file."""
        (self.left / "second").hardlink_to(self.left / "pkg" / "file")
        set_flag("uchg", str(self.left / "second"))
        self.assert_removed()


class BesideTheSandboxTests(LeftoverCase):
    """Nothing outside the sandbox changes while it is opened up."""

    def setUp(self) -> None:
        """Make files of the user that the sandbox points at."""
        super().setUp()
        self.theirs = self.root / "theirs"
        self.theirs.mkdir()
        self.note = self.theirs / "note"
        self.note.write_text("user text", encoding="utf-8")

    def test_a_link_to_a_folder_of_the_user_changes_nothing_there(self) -> None:
        """A link is removed, never followed."""
        set_flag("uchg", str(self.note))
        self.theirs.chmod(0o500)
        (self.left / "out").symlink_to(self.theirs)
        self.left.chmod(0o555)  # so that the link is still there when the sandbox is opened up
        self.assert_removed()
        self.assertEqual(stat.S_IMODE(self.theirs.stat().st_mode), 0o500, msg="mode kept")
        self.assertIn("uchg", listed("-lOd", self.note), msg="flag kept")
        self.assertEqual(self.note.read_text(encoding="utf-8"), "user text", msg="content")

    def test_a_hard_link_to_a_file_of_the_user_keeps_its_access_list(self) -> None:
        """A second name of the user's file inside the sandbox is not the worker's file."""
        (self.left / "pkg" / "theirs").hardlink_to(self.note)
        deny(self.note, "writeattr")
        (self.left / "pkg").chmod(0o555)
        self.assert_removed()
        self.assertIn("deny writeattr", listed("-le", self.note), msg="access list untouched")


class OrdinarySandboxTests(LeftoverCase):
    """What could be removed before is removed as before."""

    def test_no_second_pass_over_an_ordinary_sandbox(self) -> None:
        """One removal, nothing looked at first."""
        with mock.patch.object(shutil, "rmtree", wraps=shutil.rmtree) as removals:
            self.assert_removed()
        self.assertEqual(removals.call_count, 1, msg="removals")


class StuckSandboxTests(LeftoverCase):
    """A removal that fails for good leaves the record with the folder."""

    def test_the_record_stays_with_a_folder_that_cannot_go(self) -> None:
        """The record also guards the commits of the worker."""
        refused = PermissionError(1, "Operation not permitted")
        with mock.patch.object(shutil, "rmtree", side_effect=refused), self.assertRaises(OSError):
            self.workspace.retire(self.prepared, keep_sandbox=False)
        self.assertIn("worktree", self.records(), msg="the run's record is still there")


if __name__ == "__main__":
    unittest.main()
