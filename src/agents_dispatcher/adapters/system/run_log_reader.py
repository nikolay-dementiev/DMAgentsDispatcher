"""Reads back the processes the work log of a run says the SDK started.

A cleanup that finds a logged pid alive signals it only when its whole identity still matches, so
this reader only reports what the log says. A record it cannot read adds nothing, and the problem
it names is told to the caller; the reader never guesses a missing part.
"""

import json
from pathlib import Path

from agents_dispatcher.adapters.system.work_log_files import RUNS_FOLDER, check_run_id
from agents_dispatcher.application.ports import LoggedProcesses
from agents_dispatcher.domain.attribution import LoggedProcess
from agents_dispatcher.domain.run import RunId

STARTED_ACTION = "process.started"
ROTATED_PATTERN = "run*.log"  # `run.log` and the closed `run.<n>.log` files


class RunLogProcessReader:
    """Implements `ProcessLogReader` over the per-run files of a work log folder."""

    def __init__(self, directory: str) -> None:
        """Remember the work log folder."""
        self._directory = Path(directory)

    def logged(self, run_id: RunId) -> LoggedProcesses:
        """Return the processes of the run's `process.started` records and what was unreadable."""
        folder = self._directory / RUNS_FOLDER / run_id.value
        check_run_id(run_id.value)
        found: list[LoggedProcess] = []
        problems: list[str] = []
        try:
            files = sorted(folder.glob(ROTATED_PATTERN)) if folder.is_dir() else []
        except OSError as error:
            return LoggedProcesses((), f"cannot list {folder}: {error}")
        for path in files:
            self._read(path, found, problems)
        return LoggedProcesses(tuple(found), "; ".join(problems) if problems else None)

    @staticmethod
    def _read(path: Path, found: list[LoggedProcess], problems: list[str]) -> None:
        """Add the processes of one file; name each line that is not a record of this format."""
        try:
            lines = path.read_bytes().splitlines()
        except OSError as error:
            problems.append(f"cannot read {path.name}: {error}")
            return
        for number, line in enumerate(lines, start=1):
            entry = _entry_of(line)
            if entry is False:
                problems.append(f"{path.name} line {number} is not a record")
            elif isinstance(entry, LoggedProcess):
                found.append(entry)


def _entry_of(line: bytes) -> LoggedProcess | bool | None:
    """Return the process a line reports, None for another record, False for a damaged line.

    A line is judged alone: bytes that are not text, a number too long to read and a nesting too
    deep to parse each cost that one line, never the records around it.
    """
    try:
        record = json.loads(line.decode("utf-8"))
    except (ValueError, RecursionError):
        return False
    if not isinstance(record, dict):
        return False
    if record.get("action") != STARTED_ACTION:
        return None
    data = record.get("data")
    author = record.get("author")
    if not isinstance(data, dict) or not isinstance(author, dict):
        return False
    pid, start, process_id, boot = (
        data.get("pid"),
        data.get("process_start"),
        data.get("process_id"),
        author.get("boot_id"),
    )
    start_time = _start_time_of(start)
    if (
        not isinstance(pid, int)
        or isinstance(pid, bool)
        or not isinstance(process_id, str)
        or start_time is False
    ):
        return False
    return LoggedProcess(
        pid=pid,
        start_time=start_time,
        boot_id=boot if isinstance(boot, str) else None,
        process_id=process_id,
    )


def _start_time_of(start: object) -> float | bool | None:
    """Return the start time as a float, None when the record has none, False when unreadable."""
    if not isinstance(start, int | float) or isinstance(start, bool):
        return None
    try:
        return float(start)
    except OverflowError:
        return False
