"""The retention of the work log: old files this SDK named are removed, nothing else.

Only a regular file with one of the names the writers make is a candidate: `agentsd-YYYY-MM-DD.log`
and `agentsd-YYYY-MM-DD.N.log` in the log folder, `run.log` and `run.N.log` in a run's folder,
which is a folder named by a run id. A link, a folder and a file of any other name is never
removed, followed or changed. A run's folder is removed only when this pass emptied it. A file that
cannot be removed is reported, and the others are still handled.
"""

import errno
import os
import re
import stat
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from agents_dispatcher.domain.retention import FileState
from agents_dispatcher.domain.run import RunId

DAILY_NAME = re.compile(r"agentsd-\d{4}-\d{2}-\d{2}(\.\d+)?\.log", re.ASCII)
RUN_NAME = re.compile(r"run(\.\d+)?\.log", re.ASCII)
RUNS_FOLDER = "runs"
# Told every candidate, it answers which may go.
LogExpiry = Callable[[Sequence[FileState]], Callable[[FileState], bool]]


@dataclass(frozen=True)
class RetentionReport:
    """What a pass removed and what it could not."""

    removed: tuple[Path, ...]
    failed: tuple[tuple[Path, str], ...]


def apply_retention(
    directory: str,
    expiry: LogExpiry,
    kept_runs: frozenset[str] | None = frozenset(),
) -> RetentionReport:
    """Remove the work-log files below `directory` that `expiry` says may go.

    `expiry` is told the state of every candidate first and answers for each one. The folder of a
    run named in `kept_runs` (a run that is not over, or is in quarantine) is never touched: its
    log is what a later cleanup reads. `None` means the kept runs could not be found out, and then
    no run folder is touched at all.
    """
    removed: list[Path] = []
    failed: list[tuple[Path, str]] = []
    found = _candidates(Path(directory), failed)
    expired = expiry(tuple(state for _, state in found))
    for path, state in found:
        run = path.parent.name if path.name.startswith("run") else None
        if run is not None and (kept_runs is None or run in kept_runs):
            continue
        if expired(state):
            _remove_unchanged(path, state, removed, failed)
    for folder in dict.fromkeys(path.parent for path in removed):
        if folder.parent == Path(directory) / RUNS_FOLDER:
            _remove_if_empty(folder, failed)
    return RetentionReport(tuple(removed), tuple(failed))


def is_run_folder(entry: os.DirEntry[str]) -> bool:
    """Say whether an entry of the run logs is a folder, not a link, named by a run id."""
    try:
        RunId(entry.name)
    except ValueError:
        return False  # not a name this SDK gives, so nothing inside is its own
    return entry.is_dir(follow_symlinks=False)


def file_state(relative: str, status: os.stat_result) -> FileState:
    """Return the state of a file as one stat shows it."""
    return FileState(relative, status.st_ino, status.st_size, status.st_mtime_ns)


def _candidates(directory: Path, failed: list[tuple[Path, str]]) -> list[tuple[Path, FileState]]:
    """Return the regular files the writers named; a link in place of a folder is skipped."""
    named: list[os.DirEntry[str]] = []
    for entry in _entries(directory, failed):
        if entry.name == RUNS_FOLDER and entry.is_dir(follow_symlinks=False):
            for folder in _entries(Path(entry.path), failed):
                if is_run_folder(folder):
                    inside = _entries(Path(folder.path), failed)
                    named += [file for file in inside if RUN_NAME.fullmatch(file.name)]
        elif DAILY_NAME.fullmatch(entry.name):
            named.append(entry)
    found: list[tuple[Path, FileState]] = []
    for entry in named:
        path = Path(entry.path)
        try:
            status = entry.stat(follow_symlinks=False)
        except FileNotFoundError:
            continue
        except OSError as error:
            failed.append((path, str(error)))
            continue
        if stat.S_ISREG(status.st_mode):
            found.append((path, file_state(path.relative_to(directory).as_posix(), status)))
    return found


def _entries(folder: Path, failed: list[tuple[Path, str]]) -> list[os.DirEntry[str]]:
    """List a folder; one that does not exist has nothing, one that cannot be read is reported."""
    try:
        with os.scandir(folder) as scanned:
            return list(scanned)
    except FileNotFoundError:
        return []
    except OSError as error:
        failed.append((folder, str(error)))
        return []


def _remove_unchanged(
    path: Path, state: FileState, removed: list[Path], failed: list[tuple[Path, str]]
) -> None:
    """Remove the file only while it is still in the state that was judged."""
    try:
        status = os.lstat(path)
        if not stat.S_ISREG(status.st_mode) or file_state(state.path, status) != state:
            return
        path.unlink()
    except FileNotFoundError:
        return
    except OSError as error:
        failed.append((path, str(error)))
        return
    removed.append(path)


def _remove_if_empty(folder: Path, failed: list[tuple[Path, str]]) -> None:
    """Remove a run's folder that this pass emptied.

    A folder that still holds a file (a foreign one) or that is already gone stays as it is, which
    is the intent. Any other error is reported.
    """
    try:
        folder.rmdir()
    except OSError as error:
        if error.errno not in {errno.ENOTEMPTY, errno.EEXIST, errno.ENOENT}:
            failed.append((folder, str(error)))
