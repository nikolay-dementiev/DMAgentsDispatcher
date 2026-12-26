"""The retention pass of the real account: which runs keep their logs, and the pass itself.

Both the command line and the MCP server apply the pass when a run is started, with the same kept
runs, so an account that starts runs through only one of them still has its log folder bounded.
"""

import time
from collections.abc import Callable, Sequence

from agents_dispatcher.adapters.system.decision_log import RecordWriter, write_record
from agents_dispatcher.adapters.system.log_record import RecordKind, RecordLevel
from agents_dispatcher.adapters.system.work_log_maintenance import run_retention
from agents_dispatcher.adapters.system.work_log_retention import LogExpiry
from agents_dispatcher.application.errors import RunStoreError
from agents_dispatcher.application.settings import Settings
from agents_dispatcher.application.storage_report import StoragePolicy
from agents_dispatcher.composition.account_store import open_account_store
from agents_dispatcher.domain.retention import Ages, FileState, Timeline, judge_file


def runs_to_keep(settings: Settings, log: RecordWriter) -> frozenset[str] | None:
    """Return the runs whose logs a pass must not remove, or None when the store cannot be read.

    A run that is not over, or that is in quarantine or released and not yet verified absent, is
    read from its log by a later cleanup. None makes the pass leave every run folder alone.
    """
    try:
        store = open_account_store(settings)
        unfinished = {run.run_id.value for run in store.unfinished()}
        awaiting = {run_id.value for run_id in store.awaiting()}
    except (RunStoreError, OSError) as error:
        _warn(log, "retention.runs_unreadable", error)
        return None
    return frozenset(unfinished | awaiting)


def storage_policy(settings: Settings) -> StoragePolicy:
    """Return how old each thing must be; the only place that reads the retention times."""
    ages = Ages(
        text_s=settings.retention_text_s,
        diagnostics_s=settings.retention_diagnostics_s,
        sandbox_s=settings.retention_sandbox_s,
        rescue_s=settings.retention_rescue_s,
    )
    return StoragePolicy(ages, log_s=settings.retention_log_s, scratch_s=ages.sandbox_s)


def log_expiry(settings: Settings, log: RecordWriter) -> LogExpiry:
    """Return the decision for the log files; without the store no file is old enough."""

    def expiry(states: Sequence[FileState]) -> Callable[[FileState], bool]:
        try:
            store = open_account_store(settings)
            first = store.note_logs(states)
            timeline = Timeline(store.sightings())
        except (RunStoreError, OSError) as error:
            _warn(log, "retention.sightings_unreadable", error)
            return lambda _: False
        now = time.time()
        log_s = storage_policy(settings).log_s
        return lambda state: (
            judge_file(
                state.mtime_ns / 1e9,
                first.get(state.path),
                log_s,
                timeline,
                now,
            ).removable
        )

    return expiry


def apply_account_retention(settings: Settings, log: RecordWriter) -> None:
    """Note that the account was seen, apply the retention to its log folder and record it.

    A note that cannot be written is recorded and stops nothing: without it data is only counted
    younger or, at the end of a run, noted again by the write that ends it.
    """
    try:
        open_account_store(settings).note_seen()
    except (RunStoreError, OSError) as error:
        _warn(log, "retention.sighting_failed", error)
    run_retention(
        settings.logging_directory,
        log_expiry(settings, log),
        log,
        runs_to_keep(settings, log),
    )


def _warn(log: RecordWriter, action: str, error: Exception) -> None:
    write_record(
        log,
        RecordKind.LOG_FAILURE,
        RecordLevel.WARNING,
        "retention",
        action,
        data={"error": str(error)},
    )
