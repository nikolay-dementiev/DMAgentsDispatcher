"""The files of the work log: one record per line, private, flushed before the call returns.

A file is opened for appending without following a link, and no folder below the log folder may be
a link, so a link planted at a name is refused and never written through. A folder that already
exists keeps its mode.
"""

import contextlib
import os
import stat
from datetime import datetime, tzinfo
from pathlib import Path

from agents_dispatcher.application.errors import WorkLogError

FOLDER_MODE = 0o700
FILE_MODE = 0o600
RUNS_FOLDER = "runs"
RUN_FILE = "run.log"


def append_line(path: Path, line: str, root: Path) -> None:
    """Append `line` and a line feed to `path` below `root`, private, flushed to disk."""
    if "\n" in line or "\r" in line:
        message = f"cannot write the work log {path}: a record must be one line"
        raise WorkLogError(message)
    data = f"{line}\n".encode()
    try:
        _ensure_folders(path.parent, root)
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
        descriptor = os.open(path, flags, FILE_MODE)
        try:
            written = 0
            while written < len(data):
                written += os.write(descriptor, data[written:])
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except OSError as error:
        message = f"cannot write the work log {path}: {error}"
        raise WorkLogError(message) from error


def _ensure_folders(folder: Path, root: Path) -> None:
    """Make `root` and the folders below it owner-only when missing; refuse a link below `root`.

    `root` is where the user pointed the log, so a link there is the user's own choice. Everything
    below it is the SDK's, and a link in it could send a record somewhere else.
    """
    root.mkdir(mode=FOLDER_MODE, parents=True, exist_ok=True)
    current = root
    for part in folder.relative_to(root).parts:
        current = current / part
        with contextlib.suppress(FileExistsError):
            current.mkdir(mode=FOLDER_MODE)
        if not stat.S_ISDIR(os.lstat(current).st_mode):
            message = f"{current} is not a folder this SDK made"
            raise OSError(message)


class DailyLogFile:
    """Appends each record to `<directory>/agentsd-YYYY-MM-DD.log`, dated in the display zone."""

    def __init__(self, directory: str, zone: tzinfo) -> None:
        """Remember where the files live and in which zone a date is read."""
        self._directory = Path(directory)
        self._zone = zone

    def path_at(self, now_s: float) -> Path:
        """Return the file that holds the records of the local day of `now_s`."""
        day = datetime.fromtimestamp(now_s, tz=self._zone).strftime("%Y-%m-%d")
        return self._directory / f"agentsd-{day}.log"

    def append(self, line: str, now_s: float) -> None:
        """Write one record into the file of its local date."""
        append_line(self.path_at(now_s), line, self._directory)


class RunLogFile:
    """Appends each record of one run to `<directory>/runs/<run id>/run.log`.

    The file is in the log folder, not in the run's sandbox: a worker writes in its sandbox, and
    the sandbox is removed after its retention.
    """

    def __init__(self, directory: str, run_id: str) -> None:
        """Remember where the file is; a run id that could leave `runs` is refused on first use."""
        self._directory = Path(directory)
        self._run_id = run_id

    def append(self, line: str) -> None:
        """Write one record into the run's file."""
        if (
            not self._run_id
            or self._run_id in {".", ".."}
            or "/" in self._run_id
            or "\x00" in self._run_id
        ):
            message = f"cannot write the work log of run {self._run_id!r}: not a run id"
            raise WorkLogError(message)
        path = self._directory / RUNS_FOLDER / self._run_id / RUN_FILE
        append_line(path, line, self._directory)
