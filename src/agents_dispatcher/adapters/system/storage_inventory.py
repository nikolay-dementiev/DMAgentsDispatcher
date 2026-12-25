"""What is on disk and in the store, read without creating, migrating or changing anything."""

import os
import sqlite3
import stat
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from agents_dispatcher.adapters.system.os_disk_walk import OsDiskWalk
from agents_dispatcher.adapters.system.sqlite_run_lister import (
    open_read_only,
    run_select,
    store_exists,
)
from agents_dispatcher.adapters.system.sqlite_run_store import StoredRun, stored_run
from agents_dispatcher.adapters.system.sqlite_sightings import read_log_seen, read_sightings
from agents_dispatcher.adapters.system.work_log_retention import (
    DAILY_NAME,
    RUN_NAME,
    RUNS_FOLDER,
    file_state,
    is_run_folder,
)
from agents_dispatcher.application.errors import RunStoreError
from agents_dispatcher.application.storage_report import FoundFile, FoundRun, Inventory
from agents_dispatcher.domain.retention import FileState, RunFacts, Sighting
from agents_dispatcher.domain.run import RunId, RunState

# The scratch of the login inspector lies in the run area; it has no run and is not listed.
INSPECT_FOLDER = "inspect"
SCRATCH_PREFIX = "inspect-"
DIAGNOSTICS_FOLDER = "logs"
_TEXT_BYTES = (
    "SELECT run_id, length(CAST(task AS BLOB))"
    " + coalesce(length(CAST(report_json AS BLOB)), 0)"
    " + coalesce(length(CAST(pending_json AS BLOB)), 0) FROM runs"
)
_HAS_SIGHTINGS = "SELECT 1 FROM sqlite_master WHERE name = 'account_seen'"
_HAS_LOGS = "SELECT 1 FROM sqlite_master WHERE name = 'log_seen'"


@dataclass(frozen=True)
class Places:
    """The store file, the run area and the log folder."""

    store: str
    run_area: str
    logs: str
    locks: str = ""  # the owner locks; empty: leftovers are not looked for


@dataclass(frozen=True)
class _Rows:
    """What the store says."""

    runs: tuple[StoredRun, ...] = ()
    text_bytes: tuple[tuple[str, int], ...] = ()
    seen: tuple[Sighting, ...] = ()
    logs: Mapping[str, tuple[FileState, int]] = field(default_factory=dict)


class DiskStorageInventory:
    """Looks at the three places of one account."""

    def __init__(self, places: Places, *, busy_s: float) -> None:
        """Keep where to look and how long to wait for a writer of the store, in seconds."""
        self._places = places
        self._busy_s = busy_s

    def take(self) -> Inventory:
        """Return what is there; a store that cannot be read raises, other faults are named."""
        rows = self._rows()
        failed: list[tuple[str, str]] = []
        texts = dict(rows.text_bytes)
        runs = tuple(
            self._found_run(run, texts.get(run.run_id.value, 0), failed) for run in rows.runs
        )
        return Inventory(
            runs=runs,
            files=self._log_files(_held(rows.runs), rows.logs, failed),
            unknown=self._strays(rows.runs, failed),
            seen=rows.seen,
            store_bytes=_size(self._places.store, failed),
            failed=tuple(failed),
            scratch=self._scratch(failed),
        )

    def take_run(self, run_id: RunId) -> tuple[FoundRun | None, tuple[tuple[str, str], ...]]:
        """Return one run as it is now, None without a row, and what could not be read."""
        row = self._row(run_id)
        if row is None:
            return None, ()
        failed: list[tuple[str, str]] = []
        return self._found_run(row[0], row[1], failed), tuple(failed)

    def _row(self, run_id: RunId) -> tuple[StoredRun, int] | None:
        """Read one run and the size of its text; nothing else of the account."""
        path = self._places.store
        try:
            if not store_exists(path):
                return None
            with closing(open_read_only(path, self._busy_s)) as connection:
                select = run_select(connection)
                if select is None:
                    return None
                key = (run_id.value,)
                found = connection.execute(f"{select} WHERE run_id = ?", key).fetchone()
                if found is None:
                    return None
                text = connection.execute(f"{_TEXT_BYTES} WHERE run_id = ?", key).fetchone()
                return stored_run(found), text[1]
        except (OSError, sqlite3.Error, KeyError, ValueError) as error:
            message = f"run store: cannot read {path}: {error}"
            raise RunStoreError(message) from error

    def _scratch(self, failed: list[tuple[str, str]]) -> tuple[FoundFile, ...]:
        """Return the scratch folders the login inspector left; a link is not one."""
        inside = os.path.join(self._places.run_area, INSPECT_FOLDER)  # noqa: PTH118
        if _is_folder(inside, failed) is not True:
            return ()
        return tuple(
            FoundFile(entry.path, _size(entry.path, failed), _written(entry, failed))
            for entry in _entries(inside, failed)
            if entry.name.startswith(SCRATCH_PREFIX) and entry.is_dir(follow_symlinks=False)
        )

    def _rows(self) -> _Rows:
        """Read the runs, the size of their text and the sightings; no store means none."""
        path = self._places.store
        try:
            if not store_exists(path):
                return _Rows()
            with closing(open_read_only(path, self._busy_s)) as connection:
                select = run_select(connection)
                if select is None:
                    return _Rows()
                found = connection.execute(f"{select} ORDER BY started_at, run_id").fetchall()
                seen = connection.execute(_HAS_SIGHTINGS).fetchone()
                return _Rows(
                    runs=tuple(stored_run(row) for row in found),
                    text_bytes=tuple(connection.execute(_TEXT_BYTES).fetchall()),
                    seen=tuple(read_sightings(connection)) if seen else (),
                    logs=read_log_seen(connection)
                    if connection.execute(_HAS_LOGS).fetchone()
                    else {},
                )
        except (OSError, sqlite3.Error, KeyError, ValueError) as error:
            message = f"run store: cannot read {path}: {error}"
            raise RunStoreError(message) from error

    def _found_run(self, run: StoredRun, text: int, failed: list[tuple[str, str]]) -> FoundRun:
        """Return one run with what of its folder is there."""
        folder = os.path.join(self._places.run_area, run.run_id.sandbox_name)  # noqa: PTH118
        present = _is_folder(folder, failed) is not False  # doubt says it is there
        inside = os.path.join(folder, DIAGNOSTICS_FOLDER)  # noqa: PTH118
        facts = RunFacts(
            state=run.state,
            mode=run.routing.mode,
            finished_at=run.finished_at,
            released_at=run.released_at,
            absence_verified_at=run.absence_verified_at,
            result_branch=run.result_branch,
            kept_reason=run.kept_reason,
            folder_present=present,
        )
        return FoundRun(
            run_id=run.run_id,
            repo=run.repo,
            facts=facts,
            text_bytes=text,
            folder=folder if present else None,
            folder_bytes=_size(folder, failed) if present else 0,
            diagnostics_bytes=(
                _size(inside, failed) if present and _is_folder(inside, failed) is True else None
            ),
            leftovers=not present and self._locked_once(run.run_id),
        )

    def _locked_once(self, run_id: RunId) -> bool:
        """Say whether the lock file of the run is still there."""
        if not self._places.locks:
            return False
        lock = os.path.join(self._places.locks, f"{run_id.value}.lock")  # noqa: PTH118
        return os.path.lexists(lock)

    def _strays(
        self, runs: tuple[StoredRun, ...], failed: list[tuple[str, str]]
    ) -> tuple[FoundFile, ...]:
        """Return what lies in the run area and belongs to no stored run."""
        ours = {run.run_id.sandbox_name for run in runs} | {INSPECT_FOLDER}
        return tuple(
            FoundFile(entry.path, _size(entry.path, failed), _written(entry, failed))
            for entry in _entries(self._places.run_area, failed)
            if entry.name not in ours
        )

    def _log_files(
        self,
        held: frozenset[str],
        noted: Mapping[str, tuple[FileState, int]],
        failed: list[tuple[str, str]],
    ) -> tuple[FoundFile, ...]:
        """Return the files the log writers named, in the log folder and in its run folders."""
        named: list[tuple[os.DirEntry[str], bool]] = []
        for entry in _entries(self._places.logs, failed):
            if entry.name == RUNS_FOLDER and entry.is_dir(follow_symlinks=False):
                for folder in _entries(entry.path, failed):
                    if is_run_folder(folder):
                        named += [
                            (file, folder.name in held)
                            for file in _entries(folder.path, failed)
                            if RUN_NAME.fullmatch(file.name) and file.is_file(follow_symlinks=False)
                        ]
            elif DAILY_NAME.fullmatch(entry.name) and entry.is_file(follow_symlinks=False):
                named.append((entry, False))
        return tuple(
            _log_file(file, self._places.logs, noted, held=kept, failed=failed)
            for file, kept in named
        )


def _held(runs: tuple[StoredRun, ...]) -> frozenset[str]:
    """Return the runs whose logs a cleanup still reads: not over, or not yet shown gone."""
    return frozenset(
        run.run_id.value
        for run in runs
        if run.state is not RunState.TERMINAL
        or (run.released_at is not None and run.absence_verified_at is None)
    )


def _log_file(
    entry: os.DirEntry[str],
    logs: str,
    noted: Mapping[str, tuple[FileState, int]],
    *,
    held: bool,
    failed: list[tuple[str, str]],
) -> FoundFile:
    """Return one log file, with the row it was first seen at if it is still in that state."""
    written = _written(entry, failed)
    first_seen = None
    if written != float("inf"):
        relative = Path(entry.path).relative_to(logs).as_posix()
        state = file_state(relative, entry.stat(follow_symlinks=False))  # cached by `_written`
        old = noted.get(relative)
        first_seen = old[1] if old is not None and old[0] == state else None
    return FoundFile(entry.path, _size(entry.path, failed), written, held, first_seen)


def _entries(folder: str, failed: list[tuple[str, str]]) -> list[os.DirEntry[str]]:
    """List a folder by name; a missing one is empty, one that cannot be read is named."""
    try:
        with os.scandir(folder) as scanned:
            return sorted(scanned, key=lambda entry: entry.name)
    except FileNotFoundError:
        return []
    except OSError as error:
        failed.append((folder, str(error)))
        return []


def _is_folder(path: str, failed: list[tuple[str, str]]) -> bool | None:
    """Say whether a folder, not a link to one, is at `path`; None and named when unseen."""
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except FileNotFoundError:
        return False
    except OSError as error:
        failed.append((path, str(error)))
        return None


def _size(path: str, failed: list[tuple[str, str]]) -> int:
    """Return the allocated bytes under `path`; what cannot be read is named and left out."""

    def name(unread: str, error: OSError) -> None:
        failed.append((unread, str(error)))

    return OsDiskWalk().measure([path], name).allocated_bytes


def _written(entry: os.DirEntry[str], failed: list[tuple[str, str]]) -> float:
    """Return the time of the last change; one that cannot be read is named and never expires."""
    try:
        return entry.stat(follow_symlinks=False).st_mtime
    except OSError as error:
        failed.append((entry.path, str(error)))
        return float("inf")
