"""Builds the one process starter of an entry point: a real start with a record on each side."""

import time
import uuid

from agents_dispatcher.adapters.system.process_ledger import WorkLogProcessLedger
from agents_dispatcher.adapters.system.process_table import LibprocProcessTable
from agents_dispatcher.adapters.system.subprocess_starter import SubprocessStarter
from agents_dispatcher.adapters.system.work_log import WorkLog
from agents_dispatcher.application.settings import Settings
from agents_dispatcher.domain.process import ProcessBasics


def new_process_id() -> str:
    """Return a fresh id for a process the SDK starts."""
    return str(uuid.uuid4())


def build_process_ledger(settings: Settings, work_log: WorkLog) -> WorkLogProcessLedger:
    """Return the ledger that writes process records to `work_log` under the settings' bounds."""
    return WorkLogProcessLedger(
        work_log,
        argv_element_bytes=settings.logging_argv_element_bytes,
        excerpt_bytes=settings.logging_excerpt_bytes,
        redaction_patterns=settings.logging_redaction_patterns,
    )


def build_process_starter(settings: Settings, work_log: WorkLog) -> SubprocessStarter:
    """Return a starter that writes its records to `work_log` under the settings' bounds."""
    table = LibprocProcessTable()

    def start_time_of(pid: int) -> float | None:
        reading = table.basics(pid)
        return reading.start_time if isinstance(reading, ProcessBasics) else None

    return SubprocessStarter(
        build_process_ledger(settings, work_log),
        new_process_id=new_process_id,
        start_time_of=start_time_of,
        monotonic=time.monotonic,
    )
