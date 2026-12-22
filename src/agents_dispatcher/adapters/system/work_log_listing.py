"""Lists the work log files a reader may open: the names the writers make, real files, no links.

`agentsd log` reads the log while writers rotate and retention removes it, so nothing here locks:
the listing is a snapshot, and a name that is gone by the time it is opened is not an error.
Only a regular file with one of the names of `work_log_retention` is listed. A link, a FIFO or a
folder at such a name, and a link in place of `runs` or of a run's folder, is never followed and is
told in the notes. Files are ordered oldest first by date and rotation number, never by name:
`run.10.log` is older than `run.2.log`.
"""

import errno
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from agents_dispatcher.adapters.system.work_log_files import RUNS_FOLDER, check_run_id
from agents_dispatcher.adapters.system.work_log_retention import DAILY_NAME, RUN_NAME
from agents_dispatcher.application.log_read import LogUnreadableError

_NUMBER = re.compile(r"\.(\d+)\.log", re.ASCII)
_DATE = re.compile(r"agentsd-(\d{4}-\d{2}-\d{2})", re.ASCII)
_LINK_REFUSALS = frozenset({errno.ELOOP, errno.EMLINK})


@dataclass(frozen=True, slots=True)
class LogFile:
    """One listed file: where it is, how it ranks by age, its change time, identity and size."""

    path: Path
    order: tuple[str, int]
    mtime: float
    identity: tuple[int, int]
    size: int


@dataclass(frozen=True, slots=True)
class Listing:
    """The files of a source, oldest first, and what was left out and why."""

    files: tuple[LogFile, ...]
    notes: tuple[str, ...]


def daily_files(directory: str) -> Listing:
    """List the daily files of the log folder."""
    return _list(Path(directory), DAILY_NAME, ())


def run_files(directory: str, run_id: str) -> Listing:
    """List the files of one run; the run id must be a single folder name."""
    check_run_id(run_id)
    root = Path(directory)
    for folder in (root / RUNS_FOLDER, root / RUNS_FOLDER / run_id):
        verdict = _folder_state(folder)
        if verdict is not None:
            return Listing((), (verdict,))
    return _list(root / RUNS_FOLDER / run_id, RUN_NAME, ())


def open_regular(path: Path) -> tuple[int, os.stat_result] | None:
    """Open a regular file for reading without blocking and without following a link.

    Returns the descriptor and its status, or None for a name that is gone, a link, a FIFO or
    anything else that is not a regular file. Any other failure is `LogUnreadableError`.
    """
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(path, flags)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as error:
        if error.errno in _LINK_REFUSALS:
            return None
        msg = f"cannot open {path}: {error}"
        raise LogUnreadableError(msg) from error
    try:
        status = os.fstat(descriptor)
    except OSError as error:
        os.close(descriptor)
        msg = f"cannot look at {path}: {error}"
        raise LogUnreadableError(msg) from error
    if not stat.S_ISREG(status.st_mode):
        os.close(descriptor)
        return None
    return descriptor, status


def _folder_state(folder: Path) -> str | None:
    """Return a note when `folder` is a link or not a folder; None when it is one or is missing."""
    try:
        status = os.lstat(folder)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as error:
        msg = f"cannot look at {folder}: {error}"
        raise LogUnreadableError(msg) from error
    if stat.S_ISDIR(status.st_mode):
        return None
    return f"{folder} is not a real folder (a link or a file): not followed"


def _list(folder: Path, name: re.Pattern[str], notes: tuple[str, ...]) -> Listing:
    """List the files of `folder` whose names match, oldest first."""
    try:
        with os.scandir(folder) as scanned:
            entries = list(scanned)
    except FileNotFoundError:
        return Listing((), notes)
    except NotADirectoryError as error:
        if notes:
            return Listing((), notes)
        msg = f"cannot list {folder}: {error}"
        raise LogUnreadableError(msg) from error
    except OSError as error:
        msg = f"cannot list {folder}: {error}"
        raise LogUnreadableError(msg) from error
    found: list[LogFile] = []
    told = list(notes)
    for entry in entries:
        if not name.fullmatch(entry.name):
            continue
        try:
            status = entry.stat(follow_symlinks=False)
        except FileNotFoundError:
            continue
        except OSError as error:
            msg = f"cannot look at {entry.path}: {error}"
            raise LogUnreadableError(msg) from error
        if not stat.S_ISREG(status.st_mode):
            told.append(f"{entry.path} is not a regular file: skipped")
            continue
        found.append(
            LogFile(
                Path(entry.path),
                _order_of(entry.name),
                status.st_mtime,
                (status.st_dev, status.st_ino),
                status.st_size,
            )
        )
    found.sort(key=lambda item: item.order)
    return Listing(tuple(found), tuple(told))


def _order_of(name: str) -> tuple[str, int]:
    """Rank a name by age: the date (daily files only), then the higher number the older."""
    date = _DATE.match(name)
    number = _NUMBER.search(name)
    return (date.group(1) if date else "", -int(number.group(1)) if number else 0)
