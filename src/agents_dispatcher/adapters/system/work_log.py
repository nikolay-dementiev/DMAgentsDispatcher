"""The work log as the components use it: one call writes one record to the right files.

A record goes to the daily file; a record of a run also goes to the run's own file. The identity
of the process (name, pid, start time, caller) is read once and stamped on every record. A write
that fails raises `WorkLogError`; what a caller does about it is its own policy.
"""

import contextlib
import os
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from agents_dispatcher.adapters.system.boot_identity import SystemBootIdentity
from agents_dispatcher.adapters.system.log_excerpt import REDACTED, compile_patterns
from agents_dispatcher.adapters.system.log_record import (
    RecordAuthor,
    RecordExec,
    RecordKind,
    RecordLevel,
    RecordResult,
    build_record,
)
from agents_dispatcher.adapters.system.process_table import LibprocProcessTable
from agents_dispatcher.adapters.system.work_log_files import DailyLogFile, RunLogFile, check_run_id
from agents_dispatcher.adapters.system.work_log_outbox import RunOutbox
from agents_dispatcher.application.errors import WorkLogError
from agents_dispatcher.application.settings import Settings
from agents_dispatcher.domain.process import ProcessBasics
from agents_dispatcher.domain.run import RunId

_LEVEL_ORDER = (RecordLevel.DEBUG, RecordLevel.INFO, RecordLevel.WARNING, RecordLevel.ERROR)


@dataclass(frozen=True)
class LogIdentity:
    """Who the process is, as every record it writes says."""

    process_name: str
    pid: int
    process_start: float | None
    caller: str | None
    boot_id: str | None = None


def current_identity(caller: str | None = None) -> LogIdentity:
    """Read the identity of this process; an unreadable start time is `None`, never invented."""
    pid = os.getpid()
    basics = LibprocProcessTable().basics(pid)
    start = basics.start_time if isinstance(basics, ProcessBasics) else None
    name = Path(sys.argv[0]).name if sys.argv and sys.argv[0] else "python"
    return LogIdentity(
        process_name=name,
        pid=pid,
        process_start=start,
        caller=caller,
        boot_id=SystemBootIdentity(sys.platform).boot_id(),
    )


FAIL_CLOSED = "fail_closed"
BUFFERED_ACTIVE = "buffered_active"


@dataclass(frozen=True)
class FailurePolicy:
    """What a record that cannot be written means (`logging.failure_policy`).

    `fail_closed` makes it an error. `buffered_active` lets a record that belongs to a run go
    into the outbox for at most `window_s` seconds and `outbox_bytes` bytes; a record that
    belongs to no run (the start of one) is an error under both.
    """

    name: str
    window_s: float
    outbox_bytes: int
    batch_records: int
    outbox_directory: str = ""


# The policy of a log that is given none: every failure is an error, so the outbox is never used and
# its bounds are inert. The tunable values come from the settings file, never from here.
FAIL_CLOSED_POLICY = FailurePolicy(FAIL_CLOSED, window_s=0.0, outbox_bytes=0, batch_records=1)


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
        policy: FailurePolicy = FAIL_CLOSED_POLICY,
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
        self._policy = policy
        self._outbox = RunOutbox(policy.outbox_directory, policy.outbox_bytes, policy.batch_records)
        self._failing_since: dict[str, float] = {}
        self._state = threading.Lock()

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
        exec_part: RecordExec | None = None,
        result: RecordResult | None = None,
        hold: bool = True,
    ) -> None:
        """Write one record; raise `WorkLogError` when it cannot be built or a file is unwritable.

        `exec_part` is what ran (its argv is redacted like every string) and `result` how it
        ended. With `hold=False` a record is never put in the outbox, whatever the policy: a
        process may start only after its start record is on disk.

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
            boot_id=self._identity.boot_id,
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
                exec_part=self._redacted_exec(exec_part),
                result=result,
                data=self._redacted(data),
            )
        except (TypeError, ValueError) as error:
            message = f"cannot write the work log record {action!r}: {error}"
            raise WorkLogError(message) from error
        if run_id is None or not hold or self._policy.name != BUFFERED_ACTIVE:
            self._append(line, now, run_id)
            return
        with self._state:
            self._write_buffered(line, now, run_id)

    def unavailable(self, run_id: str) -> str | None:
        """Return why the log of `run_id` cannot be written and the policy allows no more.

        The files are opened as a record would be, without writing one. Under `buffered_active`
        the answer stays None for `window_s` seconds after the first failure, and a log that
        works again delivers what the outbox holds and opens a new window for the next failure.
        """
        now = self._clock()
        with self._state:
            try:
                self._probe(now, run_id)
                if self._policy.name == BUFFERED_ACTIVE:
                    self._deliver_held(run_id, now)
            except WorkLogError as error:
                if self._policy.name != BUFFERED_ACTIVE:
                    return str(error)
                since = self._failing_since.setdefault(run_id, now)
                return str(error) if now - since > self._policy.window_s else None
            self._failing_since.pop(run_id, None)
            return None

    def close_run(self, run_id: str) -> str | None:
        """Deliver what the outbox holds for the run, at its end; return the gap that is left.

        No later record may come to deliver the held ones, so the end of the run is the last
        chance. What cannot be delivered stays in the outbox and is described, with its count and
        the reason, in a file beside it and in the returned text, never dropped silently.
        """
        if self._policy.name != BUFFERED_ACTIVE:
            return None
        with self._state:
            if not self._outbox.has_records(run_id):
                return None
            try:
                self._deliver_held(run_id, self._clock())
            except WorkLogError as error:
                text = (
                    f"{self._outbox.count(run_id)} records of run {run_id} could not be "
                    f"delivered to the work log at its end and stay in the outbox: {error}"
                )
                with contextlib.suppress(WorkLogError):  # the text is returned either way
                    self._outbox.note_gap(run_id, text)
                return text
            self._failing_since.pop(run_id, None)
            return None

    def _append(self, line: str, now: float, run_id: str | None) -> None:
        """Write one built line to the daily file and, for a run, to the run's file."""
        self._daily.append(line, now)
        if run_id is not None:
            RunLogFile(self._directory, run_id, self._rotate_bytes).append(line)

    def _probe(self, now: float, run_id: str) -> None:
        """Open the daily file and the run's file the way a record would, writing nothing."""
        self._daily.probe(now)
        RunLogFile(self._directory, run_id, self._rotate_bytes).probe()

    def _write_buffered(self, line: str, now: float, run_id: str) -> None:
        """Write a run's record behind what is held; hold it when the log still fails."""
        try:
            self._deliver_held(run_id, now)
            self._append(line, now, run_id)
        except WorkLogError as error:
            since = self._failing_since.setdefault(run_id, now)
            if now - since > self._policy.window_s:
                message = (
                    f"the work log of run {run_id} has been unwritable for more than "
                    f"{self._policy.window_s:g} s: {error}"
                )
                raise WorkLogError(message) from error
            self._outbox.hold(run_id, line)
            return
        self._failing_since.pop(run_id, None)

    def _deliver_held(self, run_id: str, now: float) -> None:
        """Write the records the outbox holds for the run, oldest first."""
        if self._outbox.has_records(run_id):
            self._outbox.deliver(run_id, lambda held: self._append(held, now, run_id))

    def _redacted_exec(self, part: RecordExec | None) -> RecordExec | None:
        """Return `part` with every pattern replaced in the argument vector."""
        if part is None:
            return None
        return RecordExec(
            argv=tuple(str(self._redacted(item)) for item in part.argv),
            cwd=part.cwd,
            env_names=part.env_names,
        )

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


class WorkLogGuard:
    """Tells the supervisor, through the `LogGuard` port, whether the run's log still works."""

    def __init__(self, log: WorkLog) -> None:
        """Remember the work log whose policy decides."""
        self._log = log

    def unavailable(self, run_id: RunId) -> str | None:
        """Return why the run's log cannot be written and the policy allows no more, else None."""
        return self._log.unavailable(run_id.value)


class RunNotes:
    """The supervisor's notes about one run: free text, written as records of that run."""

    def __init__(self, log: WorkLog, run_id: str) -> None:
        """Remember the work log and the run the notes belong to."""
        self._log = log
        self._run_id = run_id

    def close(self) -> str | None:
        """Deliver the records held for this run; return the gap that is left, if any."""
        return self._log.close_run(self._run_id)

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
        policy=FailurePolicy(
            name=settings.logging_failure_policy,
            window_s=settings.logging_buffered_active_s,
            outbox_bytes=settings.logging_outbox_bytes,
            batch_records=settings.logging_delivery_batch_records,
            outbox_directory=f"{settings.store_path}/outbox",
        ),
    )
