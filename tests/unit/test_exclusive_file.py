"""Creating a file that must not exist yet: never an overwrite, never a half-written file."""

import os
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from agents_dispatcher.adapters.system.exclusive_file import create_new_file
from agents_dispatcher.application.settings import SettingsFileExistsError, SettingsFileWriteError

TEXT = "# synthetic settings\n#key = 1\n"


def mode_of(path: Path) -> int:
    """Return the permission bits of a path."""
    return stat.S_IMODE(path.stat().st_mode)


class ExclusiveFileTests(unittest.TestCase):
    """A temporary account whose home may or may not have a `.config` folder."""

    def setUp(self) -> None:
        """Make an empty home in a temporary folder."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name).resolve() / "home"
        self.home.mkdir()
        self.target = self.home / ".config" / "agents-dispatcher" / "settings.toml"

    def create(self) -> None:
        """Create the target below the home."""
        create_new_file(str(self.target), TEXT, below=str(self.home))

    def test_it_creates_the_file_with_the_text_and_owner_only_permissions(self) -> None:
        """The bytes are the text, and nobody else can read the file."""
        self.create()
        self.assertEqual(self.target.read_bytes(), TEXT.encode("utf-8"), msg="the text, as bytes")
        self.assertEqual(mode_of(self.target), 0o600, msg="owner read and write only")

    def test_it_makes_the_missing_folders_owner_only_and_leaves_the_home_alone(self) -> None:
        """A fresh account has no `.config`; each folder made is 0700."""
        before = mode_of(self.home)
        self.create()
        self.assertEqual(mode_of(self.home / ".config"), 0o700, msg=".config is owner only")
        self.assertEqual(mode_of(self.target.parent), 0o700, msg="the folder is owner only")
        self.assertEqual(mode_of(self.home), before, msg="the home keeps its mode")

    def test_a_folder_that_exists_keeps_its_mode(self) -> None:
        """Only folders it makes get 0700; an existing one is never changed."""
        config = self.home / ".config"
        config.mkdir(mode=0o750)
        self.create()
        self.assertEqual(mode_of(config), 0o750, msg="the existing folder was not changed")

    def test_when_no_folder_is_missing_none_of_them_changes_its_mode(self) -> None:
        """Both the settings folder and `.config` exist at 0755: init leaves them at 0755."""
        self.addCleanup(os.umask, os.umask(0))
        config = self.home / ".config"
        config.mkdir(mode=0o755)
        self.target.parent.mkdir(mode=0o755)
        self.create()
        self.assertEqual(mode_of(config), 0o755, msg=".config keeps its mode")
        self.assertEqual(mode_of(self.target.parent), 0o755, msg="the folder keeps its mode")

    def test_an_existing_file_is_refused_by_name_and_left_untouched(self) -> None:
        """No overwrite: same bytes, same inode, same modification time."""
        self.target.parent.mkdir(parents=True)
        self.target.write_text("mine\n", encoding="utf-8")
        before = self.target.stat()
        with self.assertRaises(SettingsFileExistsError, msg="refused") as caught:
            self.create()
        self.assertIn(str(self.target), str(caught.exception), msg="the path is named")
        after = self.target.stat()
        self.assertEqual(self.target.read_text(encoding="utf-8"), "mine\n", msg="the same bytes")
        self.assertEqual(
            (after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns), msg="untouched"
        )

    def test_an_empty_existing_file_is_still_a_file_that_exists(self) -> None:
        """Existence decides, not content."""
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"")
        with self.assertRaises(SettingsFileExistsError, msg="refused"):
            self.create()
        self.assertEqual(self.target.read_bytes(), b"", msg="still empty")

    def test_a_link_at_the_target_is_refused_and_never_followed(self) -> None:
        """A dangling link is not free ground, and the file it points to is not written."""
        self.target.parent.mkdir(parents=True)
        elsewhere = self.home / "elsewhere.toml"
        self.target.symlink_to(elsewhere)
        with self.assertRaises(SettingsFileExistsError, msg="refused"):
            self.create()
        self.assertFalse(elsewhere.exists(), msg="nothing was written through the link")

    def test_no_temporary_file_is_left_after_success_or_refusal(self) -> None:
        """The folder holds only the file."""
        self.create()
        with self.assertRaises(SettingsFileExistsError, msg="the second call is refused"):
            self.create()
        self.assertEqual(
            sorted(path.name for path in self.target.parent.iterdir()),
            ["settings.toml"],
            msg="no temporary file",
        )

    def test_a_folder_that_cannot_be_made_is_a_write_failure_naming_the_path(self) -> None:
        """`.config` is a file: nothing is created and the message names the target."""
        (self.home / ".config").write_text("not a folder", encoding="utf-8")
        with self.assertRaises(SettingsFileWriteError, msg="not written") as caught:
            self.create()
        self.assertIn(str(self.target), str(caught.exception), msg="the path is named")
        self.assertEqual(
            sorted(path.name for path in self.home.iterdir()), [".config"], msg="nothing was added"
        )

    def test_a_target_outside_the_allowed_root_is_refused(self) -> None:
        """Folders are made only below the root the caller names."""
        outside = Path(tempfile.gettempdir()).resolve() / "outside-agentsd-test" / "settings.toml"
        with self.assertRaises(SettingsFileWriteError, msg="refused"):
            create_new_file(str(outside), TEXT, below=str(self.home))
        self.assertFalse(outside.parent.exists(), msg="no folder was made outside")

    def test_a_target_with_a_parent_step_is_refused(self) -> None:
        """`..` could lead out of the root although the root is lexically a parent."""
        sneaky = self.home / "sub" / ".." / ".." / "outside" / "settings.toml"
        with self.assertRaises(SettingsFileWriteError, msg="refused"):
            create_new_file(str(sneaky), TEXT, below=str(self.home))
        self.assertFalse((self.home.parent / "outside").exists(), msg="nothing was made outside")

    def test_a_failed_cleanup_does_not_hide_that_the_file_exists(self) -> None:
        """The caller is told the file exists, and also that the temporary file stayed."""
        self.target.parent.mkdir(parents=True)
        self.target.write_text("mine\n", encoding="utf-8")
        with (
            mock.patch.object(Path, "unlink", side_effect=OSError("denied")),
            self.assertRaises(SettingsFileExistsError, msg="still the exists failure") as caught,
        ):
            self.create()
        self.assertIn("denied", str(caught.exception), msg="the cleanup problem is told too")

    def test_a_failed_cleanup_after_success_is_reported_and_the_file_exists(self) -> None:
        """The file was made, and the message says only the temporary file is left."""
        with (
            mock.patch.object(Path, "unlink", side_effect=OSError("denied")),
            self.assertRaises(SettingsFileWriteError, msg="reported") as caught,
        ):
            self.create()
        self.assertTrue(self.target.exists(), msg="the settings file was created")
        self.assertIn("temporary file", str(caught.exception), msg="the leftover is named")

    def test_exactly_one_of_many_simultaneous_creators_wins_with_a_whole_file(self) -> None:
        """The loser is told the file exists; the file is complete whoever wins."""
        results: list[str] = []
        start = threading.Barrier(8)

        def attempt() -> None:
            start.wait()
            try:
                self.create()
            except SettingsFileExistsError:
                results.append("exists")
            except Exception as error:  # noqa: BLE001 - recorded so the test can name it
                results.append(f"crashed: {error!r}")
            else:
                results.append("created")

        threads = [threading.Thread(target=attempt) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertEqual(results.count("created"), 1, msg="one creator wins")
        self.assertEqual(results.count("exists"), 7, msg="the others are told it exists")
        self.assertEqual(self.target.read_bytes(), TEXT.encode("utf-8"), msg="a whole file")
        self.assertEqual(
            [path.name for path in self.target.parent.iterdir()],
            ["settings.toml"],
            msg="no leftovers",
        )


if __name__ == "__main__":
    unittest.main()
