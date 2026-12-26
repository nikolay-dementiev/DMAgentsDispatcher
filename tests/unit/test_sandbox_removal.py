"""A sandbox is removed whatever the worker left on its own files, against real Git and files."""

import io
import os
import shutil
import stat
import subprocess
import sys
import unittest
from pathlib import Path
from typing import TYPE_CHECKING
from unittest import mock

from agents_dispatcher.adapters.system import tree_removal, tree_unlock
from agents_dispatcher.application.cleanup_notes import added_notes
from agents_dispatcher.application.errors import ProcessStartError
from agents_dispatcher.application.ports import ProcessResult, ProcessStarter
from tests.support.folder_modes import set_folder_mode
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
        set_folder_mode(self.left / "pkg", 0o555)
        set_folder_mode(self.left, 0o555)
        self.assert_removed()

    def test_a_folder_with_no_permission_at_all(self) -> None:
        """It cannot even be listed."""
        (self.left / "pkg").chmod(0)
        self.assert_removed()

    def test_the_sandbox_itself_is_closed(self) -> None:
        """It cannot be listed and keeps its entries until it is unlocked too."""
        deny(self.sandbox, "delete_child,list")
        set_folder_mode(self.sandbox, 0o500)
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

    def test_an_access_list_that_hides_what_a_file_is(self) -> None:
        """Neither its attributes nor its list may be read."""
        deny(self.left / "pkg" / "file", "delete,readattr,readsecurity")
        deny(self.left / "pkg", "delete_child")
        self.assert_removed()

    def test_access_lists_that_hide_a_folder(self) -> None:
        """The same on the folder."""
        deny(self.left / "pkg", "delete,readattr,readsecurity")
        self.assert_removed()

    def test_links_with_access_lists(self) -> None:
        """A link has a list of its own; one of them also hides what the link is."""
        for name, rights in (("plain", "delete"), ("hidden", "delete,readattr,readsecurity")):
            link = self.left / "pkg" / name
            link.symlink_to("nowhere")
            tool("/bin/chmod", "-h", "+a", f"everyone deny {rights}", str(link))
        set_folder_mode(self.left / "pkg", 0o555)
        self.assert_removed()

    def test_something_locked_far_below_the_longest_path(self) -> None:
        """A path of more than 1024 bytes cannot be named; the folders are brought up."""
        names = ["d" * 100] * 14
        descriptor = os.open(self.left, os.O_RDONLY)
        for name in names:
            os.mkdir(name, dir_fd=descriptor)
            descriptor, above = os.open(name, os.O_RDONLY, dir_fd=descriptor), descriptor
            os.close(above)
        os.close(os.open("file", os.O_CREAT | os.O_WRONLY, dir_fd=descriptor))
        os.fchmod(descriptor, 0o500)
        os.close(descriptor)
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
        set_folder_mode(self.theirs, 0o500)
        (self.left / "out").symlink_to(self.theirs)
        set_folder_mode(
            self.left, 0o555
        )  # so that the link is still there when the sandbox is opened up
        self.assert_removed()
        self.assertEqual(stat.S_IMODE(self.theirs.stat().st_mode), 0o500, msg="mode kept")
        self.assertIn("uchg", listed("-lOd", self.note), msg="flag kept")
        self.assertEqual(self.note.read_text(encoding="utf-8"), "user text", msg="content")

    def test_a_hard_link_to_a_file_of_the_user_keeps_its_access_list(self) -> None:
        """A second name of the user's file inside the sandbox is not the worker's file."""
        (self.left / "pkg" / "theirs").hardlink_to(self.note)
        deny(self.note, "writeattr")
        set_folder_mode(self.left / "pkg", 0o555)
        self.assert_removed()
        self.assertIn("deny writeattr", listed("-le", self.note), msg="access list untouched")


class OrdinarySandboxTests(LeftoverCase):
    """What could be removed before is removed as before."""

    def test_no_second_pass_over_an_ordinary_sandbox(self) -> None:
        """One removal, nothing looked at first."""
        with mock.patch.object(tree_removal, "_unlock") as unlocking:
            self.assert_removed()
        unlocking.assert_not_called()


class ConfinedUnlockTests(LeftoverCase):
    """Whatever the unlocking script does, the kernel keeps its changes in the sandbox."""

    def test_it_cannot_change_a_file_outside(self) -> None:
        """As if a swapped link had led it there."""
        theirs = self.root / "theirs"
        theirs.write_text("user text", encoding="utf-8")
        theirs.chmod(0o400)
        script = self.root / "stray.py"
        script.write_text(
            f"import os\ntry:\n    os.chmod({str(theirs.resolve())!r}, 0o777)\n"
            "except OSError as error:\n    print(f'stray: {error.strerror}')\n",
            encoding="utf-8",
        )
        set_folder_mode(self.left / "pkg", 0o555)
        stray = mock.patch.object(tree_removal, "UNLOCKER", str(script))
        with stray, self.assertRaises(OSError) as caught:
            self.workspace.retire(self.prepared, keep_sandbox=False)
        self.assertEqual(stat.S_IMODE(theirs.stat().st_mode), 0o400, msg="mode kept")
        notes = " ".join(added_notes(caught.exception))
        self.assertIn("stray: Operation not permitted", notes, msg="refused and told")


class UnlockWalkTests(LeftoverCase):
    """The walk itself follows no link, whatever also confines it."""

    def test_the_target_of_a_link_keeps_its_mode(self) -> None:
        """Run without confinement, so only the walk keeps it away."""
        theirs = self.root / "theirs-folder"
        inner = theirs / "inner"  # what a walk through the link would reach
        inner.mkdir(parents=True)
        set_folder_mode(inner, 0o500)
        self.addCleanup(set_folder_mode, inner, 0o700)
        (self.left / "pkg" / "way-out").symlink_to(theirs)
        self.assertEqual(tree_unlock.unlock(self.sandbox), [], msg="nothing refused")
        self.assertEqual(stat.S_IMODE(inner.stat().st_mode), 0o500, msg="mode kept")


class UnlockReportTests(unittest.TestCase):
    """What the unlocking could not do reaches the error of the removal."""

    def notes_after(self, starter: ProcessStarter) -> str:
        """Fail both removals and return the notes of the error; both must have been tried."""
        refused = PermissionError(13, "Permission denied")
        with (
            mock.patch.object(shutil, "rmtree", side_effect=refused) as removals,
            self.assertRaises(PermissionError) as caught,
        ):
            tree_removal.remove_tree(Path("/nowhere/sandbox"), starter)
        self.assertEqual(removals.call_count, 2, msg="tried again")
        return " ".join(added_notes(caught.exception))

    def test_a_script_that_cannot_be_started_is_a_note(self) -> None:
        """The second removal is still tried."""
        starter = mock.Mock()
        starter.run.side_effect = ProcessStartError("no sandbox-exec")
        self.assertIn("no sandbox-exec", self.notes_after(starter), msg="why")

    def test_a_script_that_ends_badly_is_a_note(self) -> None:
        """With its code and its last line."""
        starter = mock.Mock()
        starter.run.return_value = ProcessResult(3, b"", b"trace\nboom\n")
        self.assertIn("unlocking ended with 3: boom", self.notes_after(starter), msg="how")

    def test_what_the_script_says_is_a_note(self) -> None:
        """One note for each line."""
        starter = mock.Mock()
        starter.run.return_value = ProcessResult(0, b"first refusal\nsecond one\n", b"")
        self.assertIn("first refusal second one", self.notes_after(starter), msg="both")

    def test_the_script_prints_what_refused(self) -> None:
        """A folder that is not there refuses everything."""
        with mock.patch.object(sys, "stdout", io.StringIO()) as printed:
            tree_unlock.main(["/nowhere/sandbox"])
        self.assertIn("/nowhere/sandbox", printed.getvalue(), msg="told")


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
