"""Tests that every command that runs is recorded as an action, without what it was asked to do."""

import json
import unittest

from agents_dispatcher.application.errors import DecisionLogError, WorkLogError
from agents_dispatcher.application.settings import SettingsError
from tests.support.cli_book import Book, invoke
from tests.support.run_spies import RUN_ID

ID = RUN_ID.value
START = ["start", "--repo", "/work/example", "--task", "a secret brief"]


class CommandActionTests(unittest.TestCase):
    """One action record per command that ran, with its exit code."""

    def test_a_command_is_recorded_with_its_name_run_and_exit_code(self) -> None:
        """`status` of a run."""
        book = Book()
        outcome = invoke(["status", ID], book)
        self.assertEqual(
            book.actions.recorded,
            [("cli.command", {"command": "status", "run_id": ID, "exit_code": outcome.code})],
            msg="the command, the run and how it ended",
        )

    def test_a_command_that_fails_is_recorded_with_its_failure_exit_code(self) -> None:
        """A failure is an action too."""
        book = Book(factory_error=SettingsError("settings: broken"))
        outcome = invoke(["status", ID], book)
        self.assertNotEqual(outcome.code, 0, msg="it failed")
        ((_, data),) = book.actions.recorded
        self.assertEqual(data["exit_code"], outcome.code, msg="the failing code is recorded")

    def test_the_commands_that_read_only_are_recorded_too(self) -> None:
        """Nothing bypasses the log: `list`, `config show` and `config init` leave a record."""
        for argv, name in (
            (["list"], "list"),
            (["config", "show"], "config show"),
            (["config", "init"], "config init"),
        ):
            with self.subTest(command=name):
                book = Book()
                invoke(argv, book)
                ((action, data),) = book.actions.recorded
                self.assertEqual(action, "cli.command", msg="the action")
                self.assertEqual(data["command"], name, msg="the command name")

    def test_the_task_text_and_the_repository_are_never_recorded(self) -> None:
        """A brief can hold anything; the record names the command and the run only."""
        book = Book()
        invoke(START, book)
        text = json.dumps(book.actions.recorded)
        self.assertNotIn("a secret brief", text, msg="no brief")
        self.assertNotIn("/work/example", text, msg="no repository path")

    def test_help_version_and_usage_errors_are_not_actions(self) -> None:
        """Nothing ran."""
        for argv in (["--version"], ["--help"], ["status"], ["nonsense"]):
            with self.subTest(argv=argv):
                book = Book()
                invoke(argv, book)
                self.assertEqual(book.actions.recorded, [], msg="nothing recorded")

    def test_a_record_that_cannot_be_written_is_told_on_standard_error_and_the_command_stands(
        self,
    ) -> None:
        """The answer of the command is not changed; the lost record is visible."""
        book = Book()
        book.actions.error = DecisionLogError("cannot write the work log /x: disk full")
        outcome = invoke(["status", ID], book)
        self.assertIn("disk full", outcome.stderr, msg="the cause is shown")
        self.assertIn("work log could not be updated", outcome.stderr, msg="said plainly")
        self.assertEqual(outcome.code, 0, msg="the command's own exit code stands")

    def test_any_failure_of_the_log_is_told_and_never_a_traceback(self) -> None:
        """An error of a kind nobody listed still leaves the answer standing."""
        for error in (OSError("no such zone file"), ValueError("bad"), WorkLogError("full")):
            with self.subTest(error=type(error).__name__):
                book = Book()
                book.actions.error = error
                outcome = invoke(["status", ID], book)
                self.assertEqual(outcome.code, 0, msg="the answer stands")
                self.assertIn("work log could not be updated", outcome.stderr, msg="told")


if __name__ == "__main__":
    unittest.main()
