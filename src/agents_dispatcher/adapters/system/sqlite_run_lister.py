"""Reads the stored runs in time order, through a connection that cannot write.

The store file is opened read-only and only when it exists, so listing never creates the state
folder or the file, and never changes a byte of either.
"""

import os
import sqlite3
from contextlib import closing
from urllib.parse import quote

from agents_dispatcher.adapters.system.sqlite_run_store import (
    RUN_SELECT,
    RUN_SELECT_BEFORE_KEPT_REASON,
    RUN_SELECT_WITHOUT_CALLER_REF,
    shown_branch,
    stored_run,
)
from agents_dispatcher.application.errors import RunStoreError
from agents_dispatcher.application.run_listing import ListedRun, RunListQuery
from agents_dispatcher.domain.run import RunId, RunState


class SqliteRunLister:
    """A `RunLister` over the run store's file."""

    def __init__(self, path: str, *, busy_s: float) -> None:
        """Keep the store path and how long to wait for a writer, in seconds."""
        self._path = path
        self._busy_s = busy_s

    def recent(self, query: RunListQuery) -> tuple[ListedRun, ...]:
        """Return the matching runs, newest accepted first; no store file means no runs."""
        try:
            if not store_exists(self._path):
                return ()
            with closing(open_read_only(self._path, self._busy_s)) as connection:
                select = run_select(connection)
                if select is None:
                    message = f"run store: {self._path} has no run table"
                    raise RunStoreError(message)
                if query.caller_ref is not None and select == RUN_SELECT_WITHOUT_CALLER_REF:
                    return ()
                filters, values = _where(query)
                statement = f"{select}{filters} ORDER BY started_at DESC, run_id DESC LIMIT ?"
                rows = connection.execute(statement, (*values, query.limit)).fetchall()
            return tuple(_listed(row) for row in rows)
        except (OSError, sqlite3.Error) as error:
            message = f"run store: cannot read {self._path}: {error}"
            raise RunStoreError(message) from error
        except (KeyError, ValueError) as error:  # a state, reason or mode this version lacks
            message = f"run store: {self._path} holds a run this version cannot read: {error!r}"
            raise RunStoreError(message) from error


class SqliteRunDirectory:
    """A `RunDirectory` over the run store's file; it only reads."""

    def __init__(self, path: str, *, busy_s: float) -> None:
        """Keep the store path and how long to wait for a writer, in seconds."""
        self._path = path
        self._busy_s = busy_s

    def knows(self, run_id: RunId) -> bool:
        """Say whether the store holds the run; no store file means it does not."""
        try:
            if not store_exists(self._path):
                return False
            with closing(open_read_only(self._path, self._busy_s)) as connection:
                row = connection.execute(
                    "SELECT 1 FROM runs WHERE run_id = ?", (run_id.value,)
                ).fetchone()
        except (OSError, sqlite3.Error) as error:
            message = f"run store: cannot read {self._path}: {error}"
            raise RunStoreError(message) from error
        return row is not None


def store_exists(path: str) -> bool:
    """Say whether the store file is there; a folder that cannot be searched is an error."""
    try:
        os.stat(path)  # noqa: PTH116 - `Path.exists` hides permission errors on newer Pythons
    except FileNotFoundError:
        return False
    return True


def run_select(connection: sqlite3.Connection) -> str | None:
    """Return the statement that reads this file's runs, or None when it has no run table.

    A reader migrates nothing, so a column an older file lacks is read as NULL.
    """
    names = {row[1] for row in connection.execute("PRAGMA table_info(runs)")}
    if not names:
        return None
    if "caller_ref" not in names:
        return RUN_SELECT_WITHOUT_CALLER_REF
    return RUN_SELECT if "kept_reason" in names else RUN_SELECT_BEFORE_KEPT_REASON


def open_read_only(path: str, busy_s: float) -> sqlite3.Connection:
    """Open the store file so that any statement that would write it is refused."""
    return sqlite3.connect(f"file:{quote(path)}?mode=ro", uri=True, timeout=busy_s)


def _where(query: RunListQuery) -> tuple[str, list[object]]:
    """Return the WHERE clause of the filters given and its values; only fixed text is joined."""
    clauses: list[str] = []
    values: list[object] = []
    if query.state is not None:
        clauses.append("state = ?")
        values.append(query.state.name)
    if query.provider is not None:
        clauses.append("provider = ?")
        values.append(query.provider)
    if query.task_type is not None:
        clauses.append("task_type = ?")
        values.append(query.task_type)
    if query.caller_ref is not None:
        clauses.append("caller_ref = ?")
        values.append(query.caller_ref)
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), values


def _listed(row: tuple[object, ...]) -> ListedRun:
    """Build the list entry of a stored row."""
    stored = stored_run(row)
    return ListedRun(
        run_id=stored.run_id,
        task=stored.task,
        task_type=stored.routing.task_type,
        mode=stored.routing.mode,
        provider=stored.routing.provider,
        state=stored.state,
        reason=stored.terminal_reason,
        branch=shown_branch(stored, terminal=stored.state is RunState.TERMINAL),
        accepted_at=stored.started_at,
        finished_at=stored.finished_at,
        caller_ref=stored.caller_ref,
    )
