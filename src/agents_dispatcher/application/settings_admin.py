"""What the account's settings say, key by key, and where each value came from."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

DEFAULT_SOURCE = "default"
USER_SOURCE = "user"


@dataclass(frozen=True, slots=True)
class SettingEntry:
    """One setting as configured: its dotted key, its value as written, and its source."""

    key: str
    value: object
    source: str


@dataclass(frozen=True, slots=True)
class SettingsView:
    """The settings of the account: the user file's place and the entries asked for."""

    path: str
    exists: bool
    effective: bool
    entries: tuple[SettingEntry, ...]


class SettingsAdmin(Protocol):
    """Reads the account's settings without starting anything or changing a file."""

    def show(self, *, effective: bool) -> SettingsView:
        """Return the keys the user file sets, or with `effective` every key of the merge."""
        ...


SettingsAdminFactory = Callable[[], SettingsAdmin]
