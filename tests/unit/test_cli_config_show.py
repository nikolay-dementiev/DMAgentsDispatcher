"""Tests of `agentsd config show`: the settings of the account and where each value came from."""

import json
import unittest

from agents_dispatcher.application.settings import InvalidSettingsError, SettingsError
from agents_dispatcher.application.settings_admin import SettingEntry
from tests.support.cli_book import Book, invoke
from tests.support.reply import reply_error, reply_success

PATH = "/home/example/.config/agents-dispatcher/settings.toml"
ENTRIES = (
    SettingEntry("store.path", "@account-state/agents-dispatcher", "default"),
    SettingEntry("watchdog.startup_s", "45", "user"),
    SettingEntry("security.allow_write_tasks", ["implement"], "default"),
)


def book_with(entries: tuple[SettingEntry, ...] = ENTRIES, *, exists: bool = True) -> Book:
    """Return a book whose account has these settings."""
    book = Book()
    book.settings_admin.entries = entries
    book.settings_admin.exists = exists
    book.settings_admin.path = PATH
    return book


class ShowTests(unittest.TestCase):
    """What the command prints and asks."""

    def test_the_default_shows_the_users_keys_only_and_without_sources(self) -> None:
        """Not effective, not explained: the object has the file and the values, no source."""
        book = book_with()
        outcome = invoke(["config", "show"], book)
        shown = reply_success(outcome.stdout)
        self.assertEqual(outcome.code, 0, msg="a plain read succeeds")
        self.assertEqual(book.settings_admin.asked, [False], msg="the user's keys were asked for")
        self.assertEqual(
            shown["settings_file"], {"path": PATH, "exists": True}, msg="the file is named"
        )
        self.assertFalse(shown["effective"], msg="the object says what was asked")
        self.assertTrue(
            all("source" not in item for item in shown["values"]), msg="no source unless asked"
        )

    def test_effective_asks_for_every_key(self) -> None:
        """The flag reaches the reader."""
        book = book_with()
        outcome = invoke(["config", "show", "--effective"], book)
        self.assertEqual(book.settings_admin.asked, [True], msg="the whole merge was asked for")
        self.assertTrue(reply_success(outcome.stdout)["effective"], msg="shown as effective")

    def test_explain_adds_the_source_of_every_value_as_the_reader_gave_it(self) -> None:
        """A user value is shown as the user's and a default as a default."""
        outcome = invoke(["config", "show", "--effective", "--explain"], book_with())
        sources = {item["key"]: item["source"] for item in reply_success(outcome.stdout)["values"]}
        self.assertEqual(
            sources,
            {
                "store.path": "default",
                "watchdog.startup_s": "user",
                "security.allow_write_tasks": "default",
            },
            msg="each key keeps its own source",
        )

    def test_a_value_keeps_its_type(self) -> None:
        """A list stays a list and a string a string."""
        values = {
            item["key"]: item["value"]
            for item in reply_success(invoke(["config", "show"], book_with()).stdout)["values"]
        }
        self.assertEqual(values["security.allow_write_tasks"], ["implement"], msg="a list")
        self.assertEqual(values["watchdog.startup_s"], "45", msg="a string")

    def test_a_missing_file_is_not_a_failure(self) -> None:
        """An account that never wrote one has defaults; the object says the file is absent."""
        outcome = invoke(["config", "show"], book_with((), exists=False))
        shown = reply_success(outcome.stdout)
        self.assertEqual(outcome.code, 0, msg="nothing is wrong")
        self.assertEqual(shown["values"], [], msg="no user values")
        self.assertFalse(shown["settings_file"]["exists"], msg="the file is absent")

    def test_no_run_services_are_built(self) -> None:
        """The command needs no store: it works when the services cannot be built."""
        book = book_with()
        book.factory_error = RuntimeError("the store is broken")
        outcome = invoke(["config", "show"], book)
        self.assertEqual(outcome.code, 0, msg="settings do not depend on the store")
        self.assertEqual(book.factory_calls, 0, msg="the services were never built")


class TextTests(unittest.TestCase):
    """The text form is for a person and changes no exit code."""

    def test_text_lists_the_keys_and_keeps_the_exit_code(self) -> None:
        """Same answer, same code."""
        as_json = invoke(["config", "show", "--effective"], book_with())
        as_text = invoke(["config", "show", "--effective", "--format", "text"], book_with())
        self.assertEqual(as_text.code, as_json.code, msg="the format changes no exit code")
        self.assertIn("watchdog.startup_s", as_text.stdout, msg="the key is shown")
        self.assertRaises(ValueError, json.loads, as_text.stdout)


class FailureTests(unittest.TestCase):
    """A settings file that cannot be used is a failure with its own code."""

    def failure(self, error: Exception) -> tuple[int, str]:
        """Run with a reader that raises `error`; return the exit code and the failure code."""
        book = book_with()
        book.settings_admin.error = error
        outcome = invoke(["config", "show"], book)
        return outcome.code, str(reply_error(outcome.stdout)["code"])

    def test_an_invalid_file_is_invalid_settings_and_exit_2(self) -> None:
        """The user is told which key is wrong."""
        code, name = self.failure(InvalidSettingsError("settings: watchdog.x: unknown key"))
        self.assertEqual(code, 2, msg="invalid input")
        self.assertEqual(name, "INVALID_SETTINGS", msg="the code")

    def test_an_unreadable_file_is_a_settings_error_and_exit_1(self) -> None:
        """A failure of the account, not of the input."""
        code, name = self.failure(SettingsError("settings: cannot read the file"))
        self.assertEqual(code, 1, msg="a failure")
        self.assertEqual(name, "SETTINGS_ERROR", msg="the code")

    def test_a_reader_that_cannot_be_built_is_a_settings_error(self) -> None:
        """An account whose home cannot be found fails as a failure, not a trace."""
        book = book_with()
        book.admin_factory_error = SettingsError("settings: account home: not absolute")
        outcome = invoke(["config", "show"], book)
        self.assertEqual(outcome.code, 1, msg="a failure")
        self.assertIn("account home", outcome.stderr, msg="the cause is told")


class UsageTests(unittest.TestCase):
    """What is refused before anything is read."""

    def test_config_alone_asks_for_a_subcommand(self) -> None:
        """Exit 2, the usage line first, nothing read."""
        book = book_with()
        outcome = invoke(["config"], book)
        self.assertEqual(outcome.code, 2, msg="usage error")
        self.assertIn("show", outcome.stderr, msg="the subcommand is named")
        self.assertEqual(book.admin_factory_calls, 0, msg="nothing was read")

    def test_an_unknown_flag_is_refused(self) -> None:
        """No hidden options."""
        book = book_with()
        outcome = invoke(["config", "show", "--force"], book)
        self.assertEqual(outcome.code, 2, msg="usage error")
        self.assertEqual(book.admin_factory_calls, 0, msg="nothing was read")


if __name__ == "__main__":
    unittest.main()
