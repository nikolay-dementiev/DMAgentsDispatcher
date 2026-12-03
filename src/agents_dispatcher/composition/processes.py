"""Builds the one process starter of an entry point: a real start with a record on each side."""

import time
import uuid

from agents_dispatcher.adapters.system.process_ledger import WorkLogProcessLedger
from agents_dispatcher.adapters.system.process_table import LibprocProcessTable
from agents_dispatcher.adapters.system.subprocess_starter import SubprocessStarter
from agents_dispatcher.adapters.system.work_log import WorkLog
from agents_dispatcher.application.settings import Settings
from agents_dispatcher.domain.process import ProcessBasics


def build_process_starter(settings: Settings, work_log: WorkLog) -> SubprocessStarter:
    """Return a starter that writes its records to `work_log` under the settings' bounds."""
    table = LibprocProcessTable()

    def start_time_of(pid: int) -> float | None:
        reading = table.basics(pid)
        return reading.start_time if isinstance(reading, ProcessBasics) else None

    ledger = WorkLogProcessLedger(
        work_log,
        argv_element_bytes=settings.logging_argv_element_bytes,
        excerpt_bytes=settings.logging_excerpt_bytes,
        redaction_patterns=settings.logging_redaction_patterns,
    )
    return SubprocessStarter(
        ledger,
        new_process_id=lambda: str(uuid.uuid4()),
        start_time_of=start_time_of,
        monotonic=time.monotonic,
    )
