"""Reads which stored runs are held in quarantine, through a connection that cannot write."""

import sqlite3
from contextlib import closing

from agents_dispatcher.adapters.system.sqlite_run_lister import open_read_only, store_exists
from agents_dispatcher.application.errors import RunStoreError
from agents_dispatcher.domain.run import RunId, RunState

# `started_at` exists in every schema version; the count is of all held runs, not of the rows.
_HELD = (
    "SELECT run_id, count(*) OVER () FROM runs WHERE state = ? ORDER BY started_at, run_id LIMIT ?"
)


class SqliteHeldRuns:
    """A `HeldRuns` over the run store's file."""

    def __init__(self, path: str, *, busy_s: float) -> None:
        """Keep the store path and how long to wait for a writer, in seconds."""
        self._path = path
        self._busy_s = busy_s

    def held(self, limit: int) -> tuple[tuple[RunId, ...], int]:
        """Return the held runs, the oldest first; no store file means none."""
        try:
            if not store_exists(self._path):
                return (), 0
            with closing(open_read_only(self._path, self._busy_s)) as connection:
                rows = connection.execute(_HELD, (RunState.QUARANTINED.name, limit)).fetchall()
            return tuple(RunId(str(row[0])) for row in rows), int(rows[0][1]) if rows else 0
        except (OSError, sqlite3.Error, ValueError) as error:
            message = f"run store: cannot read {self._path}: {error}"
            raise RunStoreError(message) from error
