"""The work log as the components use it: one call writes one record to the right files.

A record goes to the daily file; a record of a run also goes to the run's own file. The identity
of the process (name, pid, start time, caller) is read once and stamped on every record. A write
that fails raises `WorkLogError`; what a caller does about it is its own policy.
"""

import os
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from agents_dispatcher.adapters.system.log_excerpt import REDACTED, compile_patterns
from agents_dispatcher.adapters.system.log_record import (
    RecordAuthor,
    RecordKind,
    RecordLevel,
    build_record,
)
from agents_dispatcher.adapters.system.process_table import LibprocProcessTable
from agents_dispatcher.adapters.system.work_log_files import DailyLogFile, RunLogFile, check_run_id
from agents_dispatcher.application.errors import WorkLogError
from agents_dispatcher.application.settings import Settings
from agents_dispatcher.domain.process import ProcessBasics

_LEVEL_ORDER = (RecordLevel.DEBUG, RecordLevel.INFO, RecordLevel.WARNING, RecordLevel.ERROR)


@dataclass(frozen=True)
class LogIdentity:
    """Who the process is, as every record it writes says."""

    process_name: str
    pid: int
    process_start: float | None
    caller: str | None


def current_identity(caller: str | None = None) -> LogIdentity:
    """Read the identity of this process; an unreadable start time is `None`, never invented."""
    pid = os.getpid()
    basics = LibprocProcessTable().basics(pid)
    start = basics.start_time if isinstance(basics, ProcessBasics) else None
    name = Path(sys.argv[0]).name if sys.argv and sys.argv[0] else "python"
    return LogIdentity(process_name=name, pid=pid, process_start=start, caller=caller)


class WorkLog:
    """Writes records to `<directory>/agentsd-YYYY-MM-DD.log` and `runs/<run id>/run.log`."""

    def __init__(  # noqa: PLR0913 - the place, zone, bound, clock, identity, level and patterns
        self,
        directory: str,
        zone: tzinfo,
        rotate_bytes: int,
        clock: Callable[[], float],
        identity: LogIdentity,
        *,
        level: str = "info",
        redaction_patterns: Sequence[str] = (),
    ) -> None:
        """Remember where the files are and who is writing; nothing is created yet.

        A record below `level` is not written. Text matching a redaction pattern is replaced in
        every string of a record's data.
        """
        self._directory = directory
        self._zone = zone
        self._rotate_bytes = rotate_bytes
        self._clock = clock
        self._identity = identity
        self._daily = DailyLogFile(directory, zone, rotate_bytes)
        self._minimum = _LEVEL_ORDER.index(RecordLevel(level))
        self._patterns = compile_patterns(redaction_patterns)

    def write(  # noqa: PLR0913 - the parts of a record are what the format names
        self,
        kind: RecordKind,
        level: RecordLevel,
        component: str,
        action: str,
        *,
        run_id: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        data: Mapping[str, object] | None = None,
    ) -> None:
        """Write one record; raise `WorkLogError` when it cannot be built or a file is unwritable.

        Everything that can be refused is checked before the first file is touched, so a refused
        record is never half written.
        """
        if _LEVEL_ORDER.index(level) < self._minimum:
            return
        if run_id is not None:
            check_run_id(run_id)
        now = self._clock()
        author = RecordAuthor(
            component=component,
            process_name=self._identity.process_name,
            pid=self._identity.pid,
            process_start=self._identity.process_start,
            boot_id=None,
            run_id=run_id,
            provider=provider,
            model=model,
            caller=self._identity.caller,
        )
        try:
            line = build_record(
                now_s=now,
                zone=self._zone,
                kind=kind,
                level=level,
                author=author,
                action=action,
                data=self._redacted(data),
            )
        except (TypeError, ValueError) as error:
            message = f"cannot write the work log record {action!r}: {error}"
            raise WorkLogError(message) from error
        self._daily.append(line, now)
        if run_id is not None:
            RunLogFile(self._directory, run_id, self._rotate_bytes).append(line)

    def _redacted(self, value: object) -> Any:  # noqa: ANN401 - a JSON-shaped value of any depth
        """Return `value` with every pattern replaced in every string, at every depth."""
        if isinstance(value, str):
            for pattern in self._patterns:
                value = pattern.sub(REDACTED, value)
            return value
        if isinstance(value, Mapping):
            return {key: self._redacted(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._redacted(item) for item in value]
        return value


class RunNotes:
    """The supervisor's notes about one run: free text, written as records of that run."""

    def __init__(self, log: WorkLog, run_id: str) -> None:
        """Remember the work log and the run the notes belong to."""
        self._log = log
        self._run_id = run_id

    def write(self, text: str, level: RecordLevel = RecordLevel.INFO) -> None:
        """Write one note; a failure to write raises, it is never swallowed."""
        self._log.write(
            RecordKind.ACTION,
            level,
            "supervisor",
            "supervisor.note",
            run_id=self._run_id,
            data={"text": text},
        )


def work_log_for(settings: Settings, *, caller: str | None = None) -> WorkLog:
    """Open the work log the settings describe, for this process.

    The display zone is the one the settings name, or the machine's own when they name none.
    """
    zone: tzinfo
    if settings.logging_display_time_zone:
        zone = ZoneInfo(settings.logging_display_time_zone)
    else:
        local = datetime.now().astimezone().tzinfo
        zone = local if local is not None else ZoneInfo("UTC")
    return WorkLog(
        settings.logging_directory,
        zone,
        settings.logging_rotate_bytes,
        time.time,
        current_identity(caller),
        level=settings.logging_level,
        redaction_patterns=settings.logging_redaction_patterns,
    )
