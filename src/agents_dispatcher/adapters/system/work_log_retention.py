"""The retention of the work log: old files this SDK named are removed, nothing else.

Only a regular file with one of the names the writers make is a candidate: `agentsd-YYYY-MM-DD.log`
and `agentsd-YYYY-MM-DD.N.log` in the log folder, `run.log` and `run.N.log` in a run's folder. A
link, a folder and a file of any other name is never removed, followed or changed. A run's folder
is removed only when this pass emptied it. A file that cannot be removed is reported, and the
others are still handled.
"""

import errno
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

DAY_S = 86400
DAILY_NAME = re.compile(r"agentsd-\d{4}-\d{2}-\d{2}(\.\d+)?\.log", re.ASCII)
RUN_NAME = re.compile(r"run(\.\d+)?\.log", re.ASCII)
RUNS_FOLDER = "runs"


@dataclass(frozen=True)
class RetentionReport:
    """What a pass removed and what it could not."""

    removed: tuple[Path, ...]
    failed: tuple[tuple[Path, str], ...]


def apply_retention(
    directory: str,
    now_s: float,
    retention_days: int,
    kept_runs: frozenset[str] | None = frozenset(),
) -> RetentionReport:
    """Remove the work-log files below `directory` that are older than `retention_days`.

    The folder of a run named in `kept_runs` (a run that is not over, or is in quarantine) is
    never touched: its log is what a later cleanup reads. `None` means the kept runs could not be
    found out, and then no run folder is touched at all.
    """
    removed: list[Path] = []
    failed: list[tuple[Path, str]] = []
    limit_s = retention_days * DAY_S
    for entry in _entries(Path(directory), failed):
        if entry.name == RUNS_FOLDER and entry.is_dir(follow_symlinks=False):
            if kept_runs is not None:
                _run_folders(Path(entry.path), now_s, limit_s, kept_runs, removed, failed)
        elif DAILY_NAME.fullmatch(entry.name):
            _remove_if_old(entry, now_s, limit_s, removed, failed)
    return RetentionReport(tuple(removed), tuple(failed))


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


def _run_folders(  # noqa: PLR0913, PLR0917 - the folder, the clock, the bound, what is kept, two reports
    runs: Path,
    now_s: float,
    limit_s: float,
    kept_runs: frozenset[str],
    removed: list[Path],
    failed: list[tuple[Path, str]],
) -> None:
    """Handle the files of every run folder below `runs`; a link in place of one is skipped."""
    for folder in _entries(runs, failed):
        if not folder.is_dir(follow_symlinks=False) or folder.name in kept_runs:
            continue
        before = len(removed)
        for entry in _entries(Path(folder.path), failed):
            if RUN_NAME.fullmatch(entry.name):
                _remove_if_old(entry, now_s, limit_s, removed, failed)
        if len(removed) > before:
            _remove_if_empty(Path(folder.path), failed)


def _remove_if_old(
    entry: os.DirEntry[str],
    now_s: float,
    limit_s: float,
    removed: list[Path],
    failed: list[tuple[Path, str]],
) -> None:
    """Remove a regular file whose last change is older than the limit."""
    path = Path(entry.path)
    try:
        status = entry.stat(follow_symlinks=False)
        if not stat.S_ISREG(status.st_mode) or now_s - status.st_mtime <= limit_s:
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
