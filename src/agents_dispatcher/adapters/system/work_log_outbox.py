"""The outbox of the work log: the records of an active run that could not be written yet.

Under the `buffered_active` policy a record of a run whose log failed is kept here, in a private
file of its own folder, and written to the log once it works again. The outbox is bounded in
bytes; time is bounded by the policy. A record is removed from the outbox only after it was
delivered.
"""

import os
from collections.abc import Callable
from pathlib import Path

from agents_dispatcher.adapters.system.work_log_files import (
    FILE_MODE,
    append_line,
    check_run_id,
)
from agents_dispatcher.application.errors import WorkLogError

_SUFFIX = ".outbox"
_NEVER_ROTATE = 1 << 62


class RunOutbox:
    """Holds the lines of each run in `<directory>/<run id>.outbox`, one record per line."""

    def __init__(self, directory: str, limit_bytes: int, batch_records: int) -> None:
        """Remember where the files are, how many bytes one run may hold and the batch size."""
        self._directory = Path(directory)
        self._limit_bytes = limit_bytes
        self._batch = batch_records

    def hold(self, run_id: str, line: str) -> None:
        """Keep `line`; raise `WorkLogError` when it would take the run's outbox past its bound."""
        path = self._path(run_id)
        held = self._size(path)
        if held + len(line.encode()) + 1 > self._limit_bytes:
            message = (
                f"the outbox of run {run_id} is full ({self._limit_bytes} bytes): "
                "the record cannot be held"
            )
            raise WorkLogError(message)
        append_line(path, line, self._directory, _NEVER_ROTATE)

    def has_records(self, run_id: str) -> bool:
        """Return whether the run has records waiting."""
        return self._size(self._path(run_id)) > 0

    def count(self, run_id: str) -> int:
        """Return how many records the run has waiting."""
        return len(self._read(self._path(run_id)))

    def note_gap(self, run_id: str, text: str) -> None:
        """Keep `text` beside the outbox of the run, so records that stay are never unexplained."""
        check_run_id(run_id)
        append_line(self._directory / f"{run_id}.gap", text, self._directory, _NEVER_ROTATE)

    def deliver(self, run_id: str, sink: Callable[[str], None]) -> None:
        """Give every held line to `sink`, oldest first, in batches; keep what it did not take.

        A line is dropped from the outbox only after `sink` took it, so a failure in the middle
        leaves the rest for the next delivery and repeats nothing.
        """
        path = self._path(run_id)
        lines = self._read(path)
        taken = 0
        try:
            while taken < len(lines):
                for line in lines[taken : taken + self._batch]:
                    sink(line)
                    taken += 1
        except WorkLogError:
            self._keep(path, lines[taken:])
            raise
        self._remove(path)

    def _path(self, run_id: str) -> Path:
        """Return the run's file; a run id that could leave the folder is refused."""
        check_run_id(run_id)
        return self._directory / f"{run_id}{_SUFFIX}"

    @staticmethod
    def _size(path: Path) -> int:
        """Return the size of the file, 0 when there is none."""
        try:
            return os.lstat(path).st_size
        except FileNotFoundError:
            return 0
        except OSError as error:
            message = f"cannot read the outbox {path}: {error}"
            raise WorkLogError(message) from error

    @staticmethod
    def _read(path: Path) -> list[str]:
        """Return the held lines."""
        try:
            return path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []
        except (OSError, UnicodeDecodeError) as error:
            message = f"cannot read the outbox {path}: {error}"
            raise WorkLogError(message) from error

    @staticmethod
    def _keep(path: Path, lines: list[str]) -> None:
        """Replace the file by the lines that are still waiting."""
        temporary = path.with_name(f"{path.name}.new")
        try:
            descriptor = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, FILE_MODE
            )
            try:
                os.write(descriptor, "".join(f"{line}\n" for line in lines).encode())
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            temporary.replace(path)
        except OSError as error:
            message = f"cannot update the outbox {path}: {error}"
            raise WorkLogError(message) from error

    @staticmethod
    def _remove(path: Path) -> None:
        """Remove a file whose records were all delivered."""
        try:
            path.unlink()
        except FileNotFoundError:
            return
        except OSError as error:
            message = f"cannot remove the outbox {path}: {error}"
            raise WorkLogError(message) from error
