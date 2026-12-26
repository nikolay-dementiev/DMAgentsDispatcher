"""The table of the times the account was seen, read and written inside the store's transactions."""

import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from agents_dispatcher.domain.retention import FileState, Sighting, sighting_due

CREATE_SEEN = (
    "CREATE TABLE IF NOT EXISTS account_seen ("
    "number INTEGER PRIMARY KEY AUTOINCREMENT, wall_s REAL NOT NULL, boot_id TEXT,"
    " continuous_s REAL NOT NULL)"
)
CREATE_LOG_SEEN = (
    "CREATE TABLE IF NOT EXISTS log_seen ("
    "path TEXT PRIMARY KEY, inode INTEGER NOT NULL, size INTEGER NOT NULL,"
    " mtime_ns INTEGER NOT NULL, sighting INTEGER NOT NULL)"
)
_NEWEST_FIRST = (
    "SELECT wall_s, boot_id, continuous_s, number FROM account_seen ORDER BY number DESC LIMIT 1"
)
_IN_ORDER = "SELECT wall_s, boot_id, continuous_s, number FROM account_seen ORDER BY number"
_LOGS = "SELECT path, inode, size, mtime_ns, sighting FROM log_seen"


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


def read_log_seen(connection: sqlite3.Connection) -> dict[str, tuple[FileState, int]]:
    """Return each noted log file with the newest row's number when it was first seen so."""
    return {row[0]: (FileState(*row[:4]), row[4]) for row in connection.execute(_LOGS)}


def write_log_seen(connection: sqlite3.Connection, states: Sequence[FileState]) -> dict[str, int]:
    """Note what is there now and return each file's first-seen row number.

    A file in another state than noted is first seen now; a row of a file that is not there goes.
    The caller holds the write transaction.
    """
    noted = read_log_seen(connection)
    newest = connection.execute(_NEWEST_FIRST).fetchone()
    now = 0 if newest is None else newest[3]
    first: dict[str, int] = {}
    for state in states:
        old = noted.get(state.path)
        first[state.path] = old[1] if old is not None and old[0] == state else now
    connection.execute("DELETE FROM log_seen")
    connection.executemany(
        "INSERT INTO log_seen (path, inode, size, mtime_ns, sighting) VALUES (?, ?, ?, ?, ?)",
        [(s.path, s.inode, s.size, s.mtime_ns, first[s.path]) for s in states],
    )
    return first
