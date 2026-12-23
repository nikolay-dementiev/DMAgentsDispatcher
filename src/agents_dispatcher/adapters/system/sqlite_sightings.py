"""The table of the times the account was seen, read and written inside the store's transactions."""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace

from agents_dispatcher.domain.retention import Sighting, sighting_due

CREATE_SEEN = (
    "CREATE TABLE IF NOT EXISTS account_seen ("
    "number INTEGER PRIMARY KEY AUTOINCREMENT, wall_s REAL NOT NULL, boot_id TEXT,"
    " continuous_s REAL NOT NULL)"
)
_NEWEST_FIRST = (
    "SELECT wall_s, boot_id, continuous_s FROM account_seen ORDER BY number DESC LIMIT 1"
)
_IN_ORDER = "SELECT wall_s, boot_id, continuous_s FROM account_seen ORDER BY number"


@dataclass(frozen=True)
class AccountClock:
    """How this process sees the account now, and the least time between two rows."""

    read: Callable[[], Sighting]
    interval_s: float


def write_due(
    connection: sqlite3.Connection, clock: AccountClock, *, ended_at: float | None = None
) -> None:
    """Add a row when one is due, and always for the end of a run; the caller holds the write.

    The row of an end has a wall time not later than `ended_at`, so that the age of what ends
    counts from this row and not from an older one.
    """
    now = clock.read()
    if ended_at is not None:
        now = replace(now, wall_s=min(now.wall_s, ended_at))
    row = connection.execute(_NEWEST_FIRST).fetchone()
    last = None if row is None else Sighting(*row)
    if ended_at is not None or sighting_due(last, now, clock.interval_s):
        connection.execute(
            "INSERT INTO account_seen (wall_s, boot_id, continuous_s) VALUES (?, ?, ?)",
            (now.wall_s, now.boot_id, now.continuous_s),
        )


def read_sightings(connection: sqlite3.Connection) -> list[Sighting]:
    """Return every row in the order of writing."""
    return [Sighting(*row) for row in connection.execute(_IN_ORDER)]
