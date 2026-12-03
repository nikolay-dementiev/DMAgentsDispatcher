"""The files of the work log: one record per line, private, flushed before the call returns.

A file is opened for appending without following a link, so a link planted at its name is refused
and never written through. A folder that already exists keeps its mode.
"""

import os
from datetime import datetime, tzinfo
from pathlib import Path

from agents_dispatcher.application.errors import WorkLogError

FOLDER_MODE = 0o700
FILE_MODE = 0o600


def append_line(path: Path, line: str) -> None:
    """Append `line` and a line feed to `path`, made private, and flush it to disk."""
    if "\n" in line or "\r" in line:
        message = f"cannot write the work log {path}: a record must be one line"
        raise WorkLogError(message)
    data = f"{line}\n".encode()
    try:
        path.parent.mkdir(mode=FOLDER_MODE, parents=True, exist_ok=True)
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
        append_line(self.path_at(now_s), line)
