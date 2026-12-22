"""Tests of `agentsd config init`: it creates the account's settings file and nothing else."""

import unittest

from agents_dispatcher.application.settings import SettingsFileExistsError, SettingsFileWriteError
from tests.support.cli_book import Book, invoke
from tests.support.reply import reply_error, reply_success

PATH = "/home/example/.config/agents-dispatcher/settings.toml"


class InitTests(unittest.TestCase):
    """What the command asks and prints."""

    def test_it_creates_the_file_once_and_names_where(self) -> None:
        """One call, the object names the path, exit 0."""
        book = Book()
        outcome = invoke(["config", "init"], book)
        self.assertEqual(outcome.code, 0, msg="created")
        self.assertEqual(
            reply_success(outcome.stdout), {"path": PATH, "created": True}, msg="object"
        )
        self.assertEqual(book.settings_admin.init_calls, 1, msg="asked once")

    def test_text_format_keeps_the_exit_code(self) -> None:
        """The text names the path and the exit code is the same."""
        outcome = invoke(["config", "init", "--format", "text"], Book())
        self.assertEqual(outcome.code, 0, msg="the same code")
        self.assertIn(PATH, outcome.stdout, msg="the path is shown")

    def test_no_run_services_are_built(self) -> None:
        """The command needs no store."""
        book = Book()
        book.factory_error = RuntimeError("the store is broken")
        outcome = invoke(["config", "init"], book)
        self.assertEqual(outcome.code, 0, msg="settings do not depend on the store")
        self.assertEqual(book.factory_calls, 0, msg="the services were never built")


class FailureTests(unittest.TestCase):
    """A file that cannot be created is a failure with its own code, and it names the path."""

    def failure(self, error: Exception) -> tuple[int, str, str]:
        """Run with an admin that raises `error`; return the exit code, failure code and stderr."""
        book = Book()
        book.settings_admin.init_error = error
        outcome = invoke(["config", "init"], book)
        return outcome.code, str(reply_error(outcome.stdout)["code"]), outcome.stderr

    def test_an_existing_file_is_exit_1_with_its_code_and_its_path(self) -> None:
        """The caller is told which file is in the way."""
        code, name, stderr = self.failure(SettingsFileExistsError(f"{PATH} already exists"))
        self.assertEqual(code, 1, msg="a failure")
        self.assertEqual(name, "SETTINGS_FILE_EXISTS", msg="the code")
        self.assertIn(PATH, stderr, msg="the path is told")

    def test_a_file_that_cannot_be_written_is_exit_1_with_its_code(self) -> None:
        """The cause reaches the caller."""
        code, name, stderr = self.failure(SettingsFileWriteError(f"cannot create {PATH}: denied"))
        self.assertEqual(code, 1, msg="a failure")
        self.assertEqual(name, "SETTINGS_FILE_NOT_WRITTEN", msg="the code")
        self.assertIn("denied", stderr, msg="the cause is told")


class UsageTests(unittest.TestCase):
    """What is refused before anything is written."""

    def test_there_is_no_flag_that_overwrites(self) -> None:
        """Neither `--force` nor `--overwrite` exists."""
        for flag in ("--force", "--overwrite", "-f"):
            with self.subTest(flag=flag):
                book = Book()
                outcome = invoke(["config", "init", flag], book)
                self.assertEqual(outcome.code, 2, msg="usage error")
                self.assertEqual(book.settings_admin.init_calls, 0, msg="nothing was written")
                self.assertEqual(book.admin_factory_calls, 0, msg="not even built")

    def test_config_alone_names_both_subcommands(self) -> None:
        """The usage error says what exists."""
        outcome = invoke(["config"], Book())
        self.assertEqual(outcome.code, 2, msg="usage error")
        self.assertIn("show", outcome.stderr, msg="show is named")
        self.assertIn("init", outcome.stderr, msg="init is named")


if __name__ == "__main__":
    unittest.main()
