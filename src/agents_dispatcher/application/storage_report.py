"""What is stored and what would be removed: the report behind `storage` and `gc`."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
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
SCRATCH = "inspector scratch"
LEFTOVERS = "leftovers"  # the worktree record and lock of a run whose folder is gone
UNKNOWN = "unknown"


@dataclass(frozen=True)
class StoragePolicy:
    """How old each thing must be."""

    ages: Ages
    log_s: float
    scratch_s: float  # not shortened for a call: a login check may be using its scratch


def shortened(policy: StoragePolicy, age_s: float) -> StoragePolicy:
    """Return the policy with no time for the data of a run longer than `age_s`.

    The only copy of a result and the log files keep their own times.
    """
    ages = policy.ages
    return replace(
        policy,
        ages=replace(
            ages,
            text_s=min(ages.text_s, age_s),
            diagnostics_s=min(ages.diagnostics_s, age_s),
            sandbox_s=min(ages.sandbox_s, age_s),
        ),
    )


@dataclass(frozen=True)
class FoundRun:
    """One stored run and what of it is on disk; `diagnostics_bytes` is None without that folder."""

    run_id: RunId
    facts: RunFacts
    text_bytes: int
    folder: str | None
    folder_bytes: int
    diagnostics_bytes: int | None
    leftovers: bool = False  # no folder, and the lock of the run is still there
    repo: str = ""  # the repository the run works in, where its worktree record is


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
    scratch: tuple[FoundFile, ...] = ()  # what the login inspector left behind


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
    outcome: str | None = None  # what `gc --apply` did: removed or failed
    error: str | None = None
    gc_removes: bool = False  # whether `gc --apply` of this version takes it

    @property
    def scratch(self) -> bool:
        """Whether this is a left-over scratch folder of the inspector."""
        return self.kind == SCRATCH

    @classmethod
    def failure(cls, run_id: RunId, error: str) -> "ReportItem":
        """Return the item that says the folder of a run could not be removed."""
        return cls(
            run_id,
            DataKind.SANDBOX.value,
            None,
            0,
            removable=True,
            because=Because.EXPIRED,
            outcome="failed",
            error=error,
            gc_removes=True,
        )


@dataclass(frozen=True)
class Totals:
    """The sizes of the report."""

    runs: int
    store_bytes: int
    log_bytes: int
    folder_bytes: int
    removable_bytes: int
    removed_bytes: int = 0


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
    of_runs = [item for run in found.runs for item in run_items(run, timeline, policy, now)]
    scratch = [_scratch_item(file, timeline, policy, now) for file in found.scratch]
    logs = [_log_item(file, timeline, policy, now) for file in found.files]
    stray = [
        ReportItem(None, UNKNOWN, file.path, file.bytes, removable=False, because=Because.UNKNOWN)
        for file in found.unknown
    ]
    every = (*of_runs, *logs, *scratch, *stray)
    totals = Totals(
        runs=len(found.runs),
        store_bytes=found.store_bytes,
        log_bytes=sum(item.bytes for item in logs),
        folder_bytes=sum(run.folder_bytes for run in found.runs),
        removable_bytes=sum(item.bytes for item in every if item.gc_removes),
    )
    return StorageReport(every, totals, found.failed)


def with_items(report: StorageReport, items: Iterable[ReportItem]) -> StorageReport:
    """Return the report with these items, and what goes and what went counted from them."""
    every = tuple(items)
    totals = replace(
        report.totals,
        removable_bytes=sum(item.bytes for item in every if item.gc_removes),
        removed_bytes=sum(item.bytes for item in every if item.outcome == "removed"),
    )
    return replace(report, items=every, totals=totals)


def run_items(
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
    diagnostics: Verdict | None = None
    taken = _folder_taken(run, timeline, policy, now)
    for kind, size, path in sizes:
        verdict = judge(kind, run.facts, policy.ages, timeline, now)
        if kind is DataKind.DIAGNOSTICS:
            diagnostics = verdict
        elif kind is DataKind.SANDBOX and verdict.removable and diagnostics is not None:
            # Removing the folder removes the diagnostics in it.
            verdict = verdict if diagnostics.removable else diagnostics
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
            gc_removes=taken and kind is not DataKind.TEXT,
        )
    if run.folder is None and run.leftovers:
        yield from _leftover_items(run, timeline, policy, now)


def _leftover_items(
    run: FoundRun, timeline: Timeline, policy: StoragePolicy, now: float
) -> Iterable[ReportItem]:
    """List what stayed of a removed folder, once its run is old enough; until then nothing."""
    if judge(DataKind.SANDBOX, run.facts, policy.ages, timeline, now).removable:
        yield ReportItem(
            run.run_id,
            LEFTOVERS,
            None,
            0,
            removable=True,
            because=Because.EXPIRED,
            ended_at=run.facts.finished_at,
            gc_removes=True,
        )


def _folder_taken(run: FoundRun, timeline: Timeline, policy: StoragePolicy, now: float) -> bool:
    """Say whether the run folder goes now; the only copy of a result is never taken."""
    if run.folder is None or only_copy(run.facts):
        return False
    kinds = [DataKind.SANDBOX]
    if run.diagnostics_bytes is not None:
        kinds.append(DataKind.DIAGNOSTICS)
    return all(judge(kind, run.facts, policy.ages, timeline, now).removable for kind in kinds)


def _scratch_item(
    file: FoundFile, timeline: Timeline, policy: StoragePolicy, now: float
) -> ReportItem:
    """Return a scratch folder; it goes like a run folder, by its own time."""
    needed = policy.scratch_s
    age = timeline.age_since(file.written_at)
    if file.written_at > now:
        verdict = Verdict(removable=False, because=Because.END_IN_FUTURE)
    elif age is None:
        verdict = Verdict(removable=False, because=Because.NO_AGE)
    elif (missing := max(needed - age, needed - (now - file.written_at))) > 0:
        verdict = Verdict(removable=False, because=Because.NOT_YET, not_before=now + missing)
    else:
        verdict = Verdict(removable=True, because=Because.EXPIRED)
    return ReportItem(
        None,
        SCRATCH,
        file.path,
        file.bytes,
        removable=verdict.removable,
        because=verdict.because,
        not_before=verdict.not_before,
        gc_removes=verdict.removable,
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
