"""The store of the real account: it notes when the account was seen, by this machine's clocks."""

import sys
import time
from collections.abc import Callable

from agents_dispatcher.adapters.system.boot_identity import SystemBootIdentity
from agents_dispatcher.adapters.system.sqlite_run_store import SqliteRunStore, write_warning
from agents_dispatcher.adapters.system.sqlite_sightings import AccountClock
from agents_dispatcher.adapters.system.system_clock import (
    MonotonicAwakeClock,
    SuspendInclusiveClock,
)
from agents_dispatcher.application.ports import AcceptStamp
from agents_dispatcher.application.settings import Settings
from agents_dispatcher.composition.wiring import STORE_FILE
from agents_dispatcher.domain.retention import Sighting


def open_account_store(
    settings: Settings, *, warn: Callable[[str], None] = write_warning
) -> SqliteRunStore:
    """Open the run store of the account; a run it ends notes that the account was seen."""
    boot = SystemBootIdentity(sys.platform)
    clock = SuspendInclusiveClock()
    awake = MonotonicAwakeClock()

    def read() -> Sighting:
        return Sighting(time.time(), boot.boot_id(), clock.now())

    def stamp() -> AcceptStamp:
        return AcceptStamp(boot.boot_id(), awake.awake_s())

    return SqliteRunStore(
        f"{settings.store_path}/{STORE_FILE}",
        epoch_s=time.time,
        busy_s=settings.sqlite_busy_s,
        warn=warn,
        account_clock=AccountClock(read, settings.retention_pass_interval_s),
        accept_stamp=stamp,
    )
