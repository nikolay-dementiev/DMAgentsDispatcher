"""The files of the work log: one record per line, private, flushed before the call returns.

A file is opened for appending without following a link, and no folder below the log folder may be
a link, so a link planted at a name is refused and never written through. A folder that already
exists keeps its mode.
"""

import contextlib
import fcntl
import os
import stat
import threading
from datetime import datetime, tzinfo
from pathlib import Path

from agents_dispatcher.application.errors import WorkLogError

# Two locks guard an append. This one keeps the threads of one process (the MCP server has several)
# from entering the file lock together; it is a lock of one process only. The advisory `flock` on
# `LOCK_NAME` below covers every process that writes the same folder, so rotation and the append
# are serialized between processes too.
_APPEND_LOCK = threading.Lock()
LOCK_NAME = "agentsd.lock"
FOLDER_MODE = 0o700
FILE_MODE = 0o600
RUNS_FOLDER = "runs"
RUN_FILE = "run.log"


def append_line(path: Path, line: str, root: Path, rotate_bytes: int) -> None:
    """Append `line` and a line feed to `path` below `root`, private, flushed to disk.

    A file that would pass `rotate_bytes` with this record is closed first as `<name>.1.log`.
    """
    if "\n" in line or "\r" in line:
        message = f"cannot write the work log {path}: a record must be one line"
        raise WorkLogError(message)
    append_line_bytes(path, f"{line}\n".encode(), root, rotate_bytes)


def append_line_bytes(path: Path, data: bytes, root: Path, rotate_bytes: int) -> None:
    """Append `data` to `path` below `root` under the locks; an empty `data` only opens the file."""
    try:
        with _APPEND_LOCK:
            _make_root(root)
            lock = os.open(root / LOCK_NAME, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, FILE_MODE)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX)
                _write_locked(path, data, root, rotate_bytes)
            finally:
                os.close(lock)  # closing the descriptor releases the lock
    except OSError as error:
        message = f"cannot write the work log {path}: {error}"
        raise WorkLogError(message) from error


def probe_line_file(path: Path, root: Path, rotate_bytes: int) -> None:
    """Open `path` as a record is written but write nothing; `WorkLogError` when it cannot be."""
    append_line_bytes(path, b"", root, rotate_bytes)


def _write_locked(path: Path, data: bytes, root: Path, rotate_bytes: int) -> None:
    """Make the folders, rotate if the record would pass the bound, then append it."""
    _ensure_folders(path.parent, root)
    _rotate_if_needed(path, len(data), rotate_bytes)
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
    descriptor = os.open(path, flags, FILE_MODE)
    try:
        _require_own_file(descriptor, path)
        written = 0
        while written < len(data):
            written += os.write(descriptor, data[written:])
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _require_own_file(descriptor: int, path: Path) -> None:
    """Refuse a file that has a second name or another owner: a record must land in our own file."""
    status = os.fstat(descriptor)
    if status.st_nlink != 1 or status.st_uid != os.geteuid():
        message = f"{path} has another name or another owner than this SDK"
        raise OSError(message)


def rotated(path: Path, number: int) -> Path:
    """Return the name of the `number`-th rotated file of `path`: `x.log` gives `x.1.log`."""
    return path.with_name(f"{path.stem}.{number}{path.suffix}")


def _rotate_if_needed(path: Path, incoming: int, rotate_bytes: int) -> None:
    """Close `path` as `.1` when this record would take it past `rotate_bytes`.

    An empty file is never rotated, so a record larger than the bound is written whole. Older
    rotated files move up one number, highest first, so none is overwritten. A name that another
    process took first means that process rotated: this one goes on and appends.
    """
    try:
        size = os.lstat(path).st_size
    except FileNotFoundError:
        return
    if size == 0 or size + incoming <= rotate_bytes:
        return
    highest = 0
    while rotated(path, highest + 1).exists():
        highest += 1
    for number in range(highest, 0, -1):
        _move(rotated(path, number), rotated(path, number + 1))
    _move(path, rotated(path, 1))


def _move(source: Path, target: Path) -> None:
    """Rename `source` to `target` without replacing a file that is already there."""
    try:
        os.link(source, target, follow_symlinks=False)
    except (FileExistsError, FileNotFoundError):
        return
    with contextlib.suppress(FileNotFoundError):
        source.unlink()


def _make_missing_parents(root: Path) -> None:
    """Make the folders above `root` that do not exist yet, owner-only; existing ones are left."""
    missing = [parent for parent in root.parents if not parent.exists()]
    for parent in reversed(missing):
        with contextlib.suppress(FileExistsError):
            parent.mkdir(mode=FOLDER_MODE)


def _make_root(root: Path) -> None:
    """Make the log root and the missing folders above it, owner-only; existing ones are left."""
    _make_missing_parents(root)
    with contextlib.suppress(FileExistsError):
        root.mkdir(mode=FOLDER_MODE)


def _ensure_folders(folder: Path, root: Path) -> None:
    """Make `root` and the folders below it owner-only when missing; refuse a link below `root`.

    `root` is where the user pointed the log, so a link there is the user's own choice. Everything
    below it is the SDK's, and a link in it could send a record somewhere else.
    """
    _make_root(root)
    current = root
    for part in folder.relative_to(root).parts:
        current = current / part
        with contextlib.suppress(FileExistsError):
            current.mkdir(mode=FOLDER_MODE)
        if not stat.S_ISDIR(os.lstat(current).st_mode):
            message = f"{current} is not a folder this SDK made"
            raise OSError(message)


def check_run_id(run_id: str) -> None:
    """Refuse an id that could name anything but one folder directly below `runs`."""
    if not run_id or run_id in {".", ".."} or "/" in run_id or "\x00" in run_id:
        message = f"cannot write the work log of run {run_id!r}: not a run id"
        raise WorkLogError(message)


class DailyLogFile:
    """Appends each record to `<directory>/agentsd-YYYY-MM-DD.log`, dated in the display zone."""

    def __init__(self, directory: str, zone: tzinfo, rotate_bytes: int) -> None:
        """Remember where the files live, in which zone a date is read and the size bound."""
        self._directory = Path(directory)
        self._zone = zone
        self._rotate_bytes = rotate_bytes

    def path_at(self, now_s: float) -> Path:
        """Return the file that holds the records of the local day of `now_s`."""
        day = datetime.fromtimestamp(now_s, tz=self._zone).strftime("%Y-%m-%d")
        return self._directory / f"agentsd-{day}.log"

    def append(self, line: str, now_s: float) -> None:
        """Write one record into the file of its local date."""
        append_line(self.path_at(now_s), line, self._directory, self._rotate_bytes)

    def probe(self, now_s: float) -> None:
        """Open the file of the local date as a record would and write nothing."""
        probe_line_file(self.path_at(now_s), self._directory, self._rotate_bytes)


class RunLogFile:
    """Appends each record of one run to `<directory>/runs/<run id>/run.log`.

    The file is in the log folder, not in the run's sandbox: a worker writes in its sandbox, and
    the sandbox is removed after its retention.
    """

    def __init__(self, directory: str, run_id: str, rotate_bytes: int) -> None:
        """Remember where the file is; a run id that could leave `runs` is refused on first use."""
        self._directory = Path(directory)
        self._run_id = run_id
        self._rotate_bytes = rotate_bytes

    def append(self, line: str) -> None:
        """Write one record into the run's file."""
        append_line(self._path(), line, self._directory, self._rotate_bytes)

    def probe(self) -> None:
        """Open the run's file as a record would and write nothing."""
        probe_line_file(self._path(), self._directory, self._rotate_bytes)

    def _path(self) -> Path:
        """Return the run's file; a run id that could leave `runs` is refused."""
        check_run_id(self._run_id)
        return self._directory / RUNS_FOLDER / self._run_id / RUN_FILE
