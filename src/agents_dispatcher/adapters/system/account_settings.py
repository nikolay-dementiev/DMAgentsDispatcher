"""Reads the settings of the real account: the shipped defaults and the user's own file."""

from pathlib import Path

from agents_dispatcher.adapters.system.exclusive_file import create_new_file
from agents_dispatcher.adapters.system.settings_loader import (
    explain_settings,
    shipped_defaults_text,
    user_settings_path,
)
from agents_dispatcher.adapters.system.settings_starter import starter_text
from agents_dispatcher.application.settings import SettingsError
from agents_dispatcher.application.settings_admin import SettingsView


class AccountSettings:
    """Shows the account's settings, and creates its settings file when it is not there."""

    def __init__(self, account_home: str) -> None:
        """Remember the account's home, where the user's file lives."""
        self._home = account_home

    def init(self) -> str:
        """Create the commented starter file; refuse when anything is at its place."""
        path = user_settings_path(self._home)
        create_new_file(path, starter_text(shipped_defaults_text()), below=self._home)
        return path

    def show(self, *, effective: bool) -> SettingsView:
        """Return the user's keys, or with `effective` every key of the merge, with sources."""
        path = user_settings_path(self._home)
        try:
            user_text: str | None = Path(path).read_text(encoding="utf-8")
        except FileNotFoundError:
            user_text = None
        except (OSError, UnicodeDecodeError) as error:
            message = f"settings: cannot read {path}: {error}"
            raise SettingsError(message) from error
        entries = explain_settings(
            defaults_text=shipped_defaults_text(),
            user_text=user_text,
            account_home=self._home,
            effective=effective,
        )
        return SettingsView(path, user_text is not None, effective, entries)
