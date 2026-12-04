"""Tests of the per-value source of the settings: what `config show` is built from."""

import re
import unittest

from agents_dispatcher.adapters.system.settings_loader import (
    explain_settings,
    shipped_defaults_text,
)
from agents_dispatcher.application.settings import InvalidSettingsError

HOME = "/home/example"
CREDENTIAL_NAME = re.compile(r"token|secret|password|passwd|credential|api[_-]?key", re.IGNORECASE)
# A parser limit, named like a token but holding a number of bytes; and the redaction patterns,
# which are regular expressions that name what to hide and hold no value of their own.
NOT_A_CREDENTIAL = {"mcp.frame.numeric_token_bytes", "logging.redaction_patterns"}


def explain(user_text: str | None, *, effective: bool = True) -> dict[str, tuple[object, str]]:
    """Return key -> (value, source) for the shipped defaults under an optional user file."""
    entries = explain_settings(
        defaults_text=shipped_defaults_text(),
        user_text=user_text,
        account_home=HOME,
        effective=effective,
    )
    return {entry.key: (entry.value, entry.source) for entry in entries}


class EffectiveTests(unittest.TestCase):
    """Every value of the merged settings, with where it came from."""

    def test_without_a_user_file_every_value_is_a_default(self) -> None:
        """No user file: the whole set, each from the defaults."""
        found = explain(None)
        self.assertIn("watchdog.startup_s", found, msg="a known key is listed")
        self.assertEqual(
            {source for _, source in found.values()}, {"default"}, msg="nothing is from the user"
        )

    def test_a_user_value_is_named_user_and_the_rest_stay_default(self) -> None:
        """The key decides the source, so the user file changes exactly the keys it sets."""
        found = explain('[watchdog]\nstartup_s = "45"\n')
        self.assertEqual(found["watchdog.startup_s"], ("45", "user"), msg="the user's value")
        others = {key for key, (_, source) in found.items() if source == "user"}
        self.assertEqual(others, {"watchdog.startup_s"}, msg="only the key the user set")

    def test_a_user_value_equal_to_the_default_is_still_from_the_user(self) -> None:
        """The source is not guessed from the value."""
        default = explain(None)["watchdog.startup_s"][0]
        found = explain(f'[watchdog]\nstartup_s = "{default}"\n')
        self.assertEqual(found["watchdog.startup_s"][1], "user", msg="written by the user")

    def test_a_list_value_is_shown_whole_and_replaced_whole(self) -> None:
        """A list is one value, as the loader treats it."""
        user = '[tasks.fix]\nmode = "write"\n[security]\nallow_write_tasks = ["implement", "fix"]\n'
        found = explain(user)
        self.assertEqual(
            found["security.allow_write_tasks"],
            (["implement", "fix"], "user"),
            msg="the user's list, whole",
        )

    def test_an_open_key_the_defaults_lack_is_listed_as_the_users(self) -> None:
        """A task the user defines is a user value although no default names it."""
        found = explain('[tasks.docs]\nmode = "read"\n')
        self.assertEqual(found["tasks.docs.mode"], ("read", "user"), msg="the new task's mode")

    def test_values_are_shown_as_written_not_expanded(self) -> None:
        """A location keeps its `@` token, so the output does not depend on the account."""
        value = explain(None)["logging.directory"][0]
        self.assertEqual(value, "@state/logs", msg="the token, not an absolute path")

    def test_no_key_or_value_is_named_like_a_credential(self) -> None:
        """The settings hold no credential, and a new key that looks like one fails here."""
        for key, (value, _) in explain(None).items():
            if key in NOT_A_CREDENTIAL:
                continue
            self.assertIsNone(CREDENTIAL_NAME.search(key), msg=f"{key} is named like a credential")
            self.assertIsNone(
                CREDENTIAL_NAME.search(str(value)), msg=f"the value of {key} looks like one"
            )


class UserOnlyTests(unittest.TestCase):
    """Without `effective`, only what the user file sets."""

    def test_no_user_file_shows_nothing(self) -> None:
        """An account that never wrote a file has nothing of its own."""
        self.assertEqual(explain(None, effective=False), {}, msg="no user values")

    def test_only_the_users_keys_are_shown(self) -> None:
        """Defaults stay out, and the source is user."""
        found = explain('[watchdog]\nstartup_s = "45"\n', effective=False)
        self.assertEqual(found, {"watchdog.startup_s": ("45", "user")}, msg="just the one key")


class RefusalTests(unittest.TestCase):
    """The user file is checked exactly as a run would check it."""

    def test_an_unknown_key_is_refused(self) -> None:
        """A typo is named, not shown."""
        with self.assertRaises(InvalidSettingsError, msg="unknown key refused"):
            explain("[watchdog]\nstartup_typo = 1\n")

    def test_a_value_out_of_range_is_refused_also_without_effective(self) -> None:
        """The check does not depend on how much is shown."""
        with self.assertRaises(InvalidSettingsError, msg="bad value refused"):
            explain('[watchdog]\nstartup_s = "0"\n', effective=False)

    def test_text_that_is_not_toml_is_refused(self) -> None:
        """A syntax error is a settings error."""
        with self.assertRaises(InvalidSettingsError, msg="syntax error refused"):
            explain("this is not toml [")


if __name__ == "__main__":
    unittest.main()
