"""Builds a Seatbelt confinement over the real census and signaller, with fast test clocks."""

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from agents_dispatcher.adapters.system.os_disk_walk import OsDiskWalk
from agents_dispatcher.adapters.system.os_signaller import OsSignaller
from agents_dispatcher.adapters.system.process_census import LibprocCensus
from agents_dispatcher.adapters.system.process_table import LibprocProcessTable
from agents_dispatcher.adapters.system.seatbelt_confinement import (
    ConfinementConfig,
    SeatbeltConfinement,
)
from agents_dispatcher.adapters.system.seatbelt_profile import ProviderProfile
from agents_dispatcher.adapters.system.system_clock import (
    MonotonicAwakeClock,
    SuspendInclusiveClock,
)
from agents_dispatcher.adapters.system.system_sleeper import SystemSleeper
from agents_dispatcher.application.containment import ContainmentCleanup
from agents_dispatcher.application.ports import (
    Confinement,
    DiskWalk,
    EgressEndpoint,
    ExecutionOutcome,
    PreparedWorkspace,
    ProcessIdentity,
    ProcessLedger,
    ProcessStarter,
    Signaller,
    WorkerCommand,
)
from agents_dispatcher.application.settings import ObservationSettings, WalkSettings
from agents_dispatcher.domain.process import ProcessKey
from agents_dispatcher.domain.routing import TaskMode
from agents_dispatcher.domain.run import Limits
from tests.support.cleanup_observer import SpyCleanupObserver
from tests.support.process_kit import NullLedger, plain_starter

# Looks every 0.1 s and path looks every 0.2 s keep the real-process tests quick.
FAST_OBSERVATION = ObservationSettings(0.1, 2.0, 0.2, 5.0, 2, 8)


# Generous: the tests that exercise these limits set their own.
ROOMY_FILE_BYTES = 1 << 40
ROOMY_DESCRIPTORS = 1024

FAST_WALK = WalkSettings(interval_s=0.2, maximum_age_s=30.0)


@dataclass
class Knobs:
    """The resource limits and the disk walk of one confinement; roomy unless a test turns one."""

    output_bytes: int = 1 << 40
    aggregate_descriptors: int = 100_000
    sandbox_bytes: int = 1 << 50
    sandbox_inodes: int = 1 << 40
    walk: DiskWalk = field(default_factory=OsDiskWalk)
    walk_settings: WalkSettings = FAST_WALK


# The shim looks for the end of the worker every 0.1 s and then writes one line.
REPORT_WRITTEN_S = 0.5


class LateWatch:
    """A confinement whose supervisor reaches its watch loop late, as on a busy machine.

    `lateness` sits in `on_started`, which runs after the shim is started and before its reports
    are read, and returns when the watch may begin.
    """

    def __init__(self, inner: Confinement, lateness: Callable[[ProcessIdentity], None]) -> None:
        """Wrap a confinement."""
        self._inner = inner
        self._lateness = lateness

    def run(  # noqa: PLR0913, PLR0917 - the port signature
        self,
        command: WorkerCommand,
        workspace: PreparedWorkspace,
        egress: EgressEndpoint,
        limits: Limits,
        on_started: Callable[[ProcessIdentity], None],
        should_stop: Callable[[], bool],
        mode: TaskMode,
    ) -> ExecutionOutcome:
        """Run as `inner` does, with the watch starting late."""

        def late(identity: ProcessIdentity) -> None:
            on_started(identity)
            self._lateness(identity)

        return self._inner.run(command, workspace, egress, limits, late, should_stop, mode)


def until_the_worker_has_ended(
    table: LibprocProcessTable, last_act: Path, bound_s: float = 60.0
) -> Callable[[ProcessIdentity], None]:
    """Hold the watch until the worker has written `last_act` and only the shim is left."""

    def hold(identity: ProcessIdentity) -> None:
        deadline = time.monotonic() + bound_s
        while not (last_act.exists() and table.group_members(identity.pgid) == [identity.pgid]):
            if time.monotonic() > deadline:
                message = f"the worker did not end within {bound_s} s"
                raise AssertionError(message)
            time.sleep(0.02)
        time.sleep(REPORT_WRITTEN_S)

    return hold


def nobody_protected(_marker: str) -> frozenset[ProcessKey]:
    """Name no other live run."""
    return frozenset()


def real_cleanup(
    table: LibprocProcessTable,
    signaller: Signaller | None = None,
    *,
    observer: SpyCleanupObserver | None = None,
) -> ContainmentCleanup:
    """Build the cleanup rounds over the real census and signaller."""
    return ContainmentCleanup(
        LibprocCensus(table),
        signaller if signaller is not None else OsSignaller(table),
        SystemSleeper(),
        FAST_OBSERVATION,
        observer if observer is not None else SpyCleanupObserver(),
    )


def real_confinement(  # noqa: PLR0913 - one keyword per thing a process test varies
    *,
    interpreter: str,
    provider: ProviderProfile,
    term_grace_s: float,
    kill_wait_s: float,
    denied: tuple[str, ...] = (),
    table: LibprocProcessTable | None = None,
    signaller: Signaller | None = None,
    protected: Callable[[str], frozenset[ProcessKey]] = nobody_protected,
    knobs: Knobs | None = None,
    starter: ProcessStarter | None = None,
    ledger: ProcessLedger | None = None,
) -> SeatbeltConfinement:
    """Build the confinement the way the composition root does, with fast observation clocks."""
    real_table = table if table is not None else LibprocProcessTable()
    limits = knobs if knobs is not None else Knobs()
    return SeatbeltConfinement(
        ConfinementConfig(
            denied_reads=denied,
            term_grace_s=term_grace_s,
            kill_wait_s=kill_wait_s,
            scan_s=0.1,
            interpreter=interpreter,
            provider=provider,
            observation=FAST_OBSERVATION,
            file_bytes=ROOMY_FILE_BYTES,
            descriptors=ROOMY_DESCRIPTORS,
            aggregate_descriptors=limits.aggregate_descriptors,
            output_bytes=limits.output_bytes,
            sandbox_bytes=limits.sandbox_bytes,
            sandbox_inodes=limits.sandbox_inodes,
            walk=limits.walk_settings,
        ),
        table=real_table,
        clock=SuspendInclusiveClock(),
        awake=MonotonicAwakeClock(),
        census=LibprocCensus(real_table),
        signaller=signaller if signaller is not None else OsSignaller(real_table),
        sleeper=SystemSleeper(),
        disk_walk=limits.walk,
        protected=protected,
        starter=starter if starter is not None else plain_starter(),
        ledger=ledger if ledger is not None else NullLedger(),
        new_process_id=lambda: str(uuid.uuid4()),
        observer=SpyCleanupObserver(),
    )
