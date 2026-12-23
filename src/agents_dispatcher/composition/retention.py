"""The retention pass of the real account: which runs keep their logs, and the pass itself.

Both the command line and the MCP server apply the pass when a run is started, with the same kept
runs, so an account that starts runs through only one of them still has its log folder bounded.
"""

import time
from collections.abc import Callable

from agents_dispatcher.adapters.system.decision_log import RecordWriter, write_record
from agents_dispatcher.adapters.system.log_record import RecordKind, RecordLevel
from agents_dispatcher.adapters.system.work_log_maintenance import run_retention
from agents_dispatcher.application.errors import RunStoreError
from agents_dispatcher.application.settings import Settings
from agents_dispatcher.composition.account_store import open_account_store
from agents_dispatcher.domain.retention import judge_file


def runs_to_keep(settings: Settings) -> frozenset[str] | None:
    """Return the runs whose logs a pass must not remove, or None when the store cannot be read.

    A run that is not over, or that is in quarantine or released and not yet verified absent, is
    read from its log by a later cleanup. None makes the pass leave every run folder alone.
    """
    try:
        store = open_account_store(settings)
        unfinished = {run.run_id.value for run in store.unfinished()}
        awaiting = {run_id.value for run_id in store.awaiting()}
    except (RunStoreError, OSError):
        return None
    return frozenset(unfinished | awaiting)


def log_expiry(settings: Settings) -> Callable[[float], bool]:
    """Return the decision for a log file; without the sightings no file is old enough."""
    try:
        seen = open_account_store(settings).sightings()
    except (RunStoreError, OSError):
        return lambda _: False
    now = time.time()
    return lambda written_at: judge_file(written_at, settings.retention_log_s, seen, now).removable


def apply_account_retention(settings: Settings, log: RecordWriter) -> None:
    """Note that the account was seen, apply the retention to its log folder and record it.

    A note that cannot be written is recorded and stops nothing: without it data is only counted
    younger or, at the end of a run, noted again by the write that ends it.
    """
    try:
        open_account_store(settings).note_seen()
    except (RunStoreError, OSError) as error:
        write_record(
            log,
            RecordKind.LOG_FAILURE,
            RecordLevel.WARNING,
            "retention",
            "retention.sighting_failed",
            data={"error": str(error)},
        )
    run_retention(
        settings.logging_directory,
        log_expiry(settings),
        log,
        runs_to_keep(settings),
    )
