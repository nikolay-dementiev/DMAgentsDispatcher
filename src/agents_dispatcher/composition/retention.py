"""The retention pass of the real account: which runs keep their logs, and the pass itself.

Both the command line and the MCP server apply the pass when a run is started, with the same kept
runs, so an account that starts runs through only one of them still has its log folder bounded.
"""

import time

from agents_dispatcher.adapters.system.decision_log import RecordWriter
from agents_dispatcher.adapters.system.sqlite_run_store import SqliteRunStore
from agents_dispatcher.adapters.system.work_log_maintenance import run_retention
from agents_dispatcher.application.errors import RunStoreError
from agents_dispatcher.application.settings import Settings
from agents_dispatcher.composition.wiring import STORE_FILE


def runs_to_keep(settings: Settings) -> frozenset[str] | None:
    """Return the runs whose logs a pass must not remove, or None when the store cannot be read.

    A run that is not over, or that is in quarantine or released and not yet verified absent, is
    read from its log by a later cleanup. None makes the pass leave every run folder alone.
    """
    store = SqliteRunStore(
        f"{settings.store_path}/{STORE_FILE}", epoch_s=time.time, busy_s=settings.sqlite_busy_s
    )
    try:
        unfinished = {run.run_id.value for run in store.unfinished()}
        awaiting = {run_id.value for run_id in store.awaiting()}
    except RunStoreError:
        return None
    return frozenset(unfinished | awaiting)


def apply_account_retention(settings: Settings, log: RecordWriter) -> None:
    """Apply the retention to the log folder of the account and record what it did."""
    run_retention(
        settings.logging_directory,
        settings.logging_retention_days,
        time.time(),
        log,
        runs_to_keep(settings),
    )
