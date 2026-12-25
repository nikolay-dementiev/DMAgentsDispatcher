"""What is stored and what would be removed: the report behind `storage` and `gc`."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Protocol

from agents_dispatcher.domain.retention import (
    Ages,
    Because,
    DataKind,
    RunFacts,
    Sighting,
    Timeline,
    Verdict,
    judge,
    judge_file,
    only_copy,
)
from agents_dispatcher.domain.run import RunId

LOG = "log"
UNKNOWN = "unknown"


@dataclass(frozen=True)
class StoragePolicy:
    """How old each thing must be."""

    ages: Ages
    log_s: float


@dataclass(frozen=True)
class FoundRun:
    """One stored run and what of it is on disk; `diagnostics_bytes` is None without that folder."""

    run_id: RunId
    facts: RunFacts
    text_bytes: int
    folder: str | None
    folder_bytes: int
    diagnostics_bytes: int | None


@dataclass(frozen=True)
class FoundFile:
    """A file or a folder that is not the data of a listed run; `held` while a cleanup needs it."""

    path: str
    bytes: int
    written_at: float
    held: bool = False
    first_seen: int | None = None  # the newest row's number when first seen in this state


@dataclass(frozen=True)
class Inventory:
    """Everything that was found, read without changing anything."""

    runs: tuple[FoundRun, ...]
    files: tuple[FoundFile, ...]
    unknown: tuple[FoundFile, ...]
    seen: tuple[Sighting, ...]
    store_bytes: int
    failed: tuple[tuple[str, str], ...]


class StorageInventory(Protocol):
    """Looks at the store, the run area and the log folder."""

    def take(self) -> Inventory:
        """Return what is there; what cannot be read is named in `failed`."""
        ...


@dataclass(frozen=True)
class ReportItem:
    """One thing that is stored."""

    run_id: RunId | None
    kind: str
    path: str | None
    bytes: int
    removable: bool
    because: Because
    not_before: float | None = None
    only_copy: bool = False
    ended_at: float | None = None


@dataclass(frozen=True)
class Totals:
    """The sizes of the report."""

    runs: int
    store_bytes: int
    log_bytes: int
    folder_bytes: int
    removable_bytes: int


@dataclass(frozen=True)
class StorageReport:
    """Every item, the totals and what could not be read."""

    items: tuple[ReportItem, ...]
    totals: Totals
    failed: tuple[tuple[str, str], ...]


class StorageReading(Protocol):
    """Makes the report of this moment."""

    def report(self) -> StorageReport:
        """Return what is stored and what would go; it changes nothing."""
        ...


StorageReadingFactory = Callable[[], StorageReading]


class ReadStorage:
    """Looks, then judges what it saw by the policy and the time of the call."""

    def __init__(
        self, inventory: StorageInventory, policy: StoragePolicy, now: Callable[[], float]
    ) -> None:
        """Keep where to look, how old things must be and the wall clock."""
        self._inventory = inventory
        self._policy = policy
        self._now = now

    def report(self) -> StorageReport:
        """Return the report of this moment."""
        return build_report(self._inventory.take(), self._policy, self._now())


def build_report(found: Inventory, policy: StoragePolicy, now: float) -> StorageReport:
    """Judge everything that was found."""
    timeline = Timeline(found.seen)
    of_runs = [item for run in found.runs for item in _run_items(run, timeline, policy, now)]
    logs = [_log_item(file, timeline, policy, now) for file in found.files]
    stray = [
        ReportItem(None, UNKNOWN, file.path, file.bytes, removable=False, because=Because.UNKNOWN)
        for file in found.unknown
    ]
    every = (*of_runs, *logs, *stray)
    totals = Totals(
        runs=len(found.runs),
        store_bytes=found.store_bytes,
        log_bytes=sum(item.bytes for item in logs),
        folder_bytes=sum(run.folder_bytes for run in found.runs),
        removable_bytes=sum(item.bytes for item in every if item.removable),
    )
    return StorageReport(every, totals, found.failed)


def _run_items(
    run: FoundRun, timeline: Timeline, policy: StoragePolicy, now: float
) -> Iterable[ReportItem]:
    """Return what of one run is there: its text, its diagnostics and the rest of its folder."""
    sizes: list[tuple[DataKind, int, str | None]] = []
    if run.text_bytes:
        sizes.append((DataKind.TEXT, run.text_bytes, None))
    if run.folder is not None:
        inside = run.diagnostics_bytes
        if inside is not None:
            sizes.append((DataKind.DIAGNOSTICS, inside, f"{run.folder}/logs"))
        sizes.append((DataKind.SANDBOX, run.folder_bytes - (inside or 0), run.folder))
    for kind, size, path in sizes:
        verdict = judge(kind, run.facts, policy.ages, timeline, now)
        yield ReportItem(
            run.run_id,
            kind.value,
            path,
            size,
            removable=verdict.removable,
            because=verdict.because,
            not_before=verdict.not_before,
            only_copy=kind is DataKind.SANDBOX and only_copy(run.facts),
            ended_at=run.facts.finished_at,
        )


def _log_item(file: FoundFile, timeline: Timeline, policy: StoragePolicy, now: float) -> ReportItem:
    """Return a log file with its verdict."""
    verdict = (
        Verdict(removable=False, because=Because.NOT_ENDED)
        if file.held
        else judge_file(file.written_at, file.first_seen, policy.log_s, timeline, now)
    )
    return ReportItem(
        None,
        LOG,
        file.path,
        file.bytes,
        removable=verdict.removable,
        because=verdict.because,
        not_before=verdict.not_before,
    )
