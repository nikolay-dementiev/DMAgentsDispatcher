"""Which processes belong to a run (O1 layer 3): four sources and the guards around them.

Pure: the caller reads the process table and passes rows in; nothing here signals or reads a file.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum

from agents_dispatcher.domain.process import ProcessKey

PROCESS_ID_ENV = "AGENTSD_PROCESS_ID"  # the variable every started process finds its id in


class Source(Enum):
    """Why a process is attributed to a run."""

    GROUP = "GROUP"  # (a) in the run's process group
    DESCENDANT = "DESCENDANT"  # (b) observed as a descendant of the shim or an attributed process
    MARKER = "MARKER"  # (c) carries the inherited run marker
    PATH = "PATH"  # (d) its cwd or an open file lies inside the run area
    LOGGED = "LOGGED"  # (e) the work log names it and every part of its identity still matches


@dataclass(frozen=True)
class ProcessRow:
    """What one look at the table showed about one process."""

    key: ProcessKey
    ppid: int
    pgid: int
    marker: str | None
    cwd: str | None
    open_paths: tuple[str, ...]
    descriptors: int
    paths_denied: bool = False  # the cwd or the open files were refused; what was read is kept
    process_id: str | None = None  # the `AGENTSD_PROCESS_ID` of its environment, when it has one
    environment_read: bool = True  # False when its environment could not be read at all


@dataclass(frozen=True)
class LoggedProcess:
    """A process the work log says the SDK started: what a cleanup must match before a signal."""

    pid: int
    start_time: float | None
    boot_id: str | None
    process_id: str


@dataclass(frozen=True)
class Refusal:
    """A logged process that is alive but was not attributed to the run, and why."""

    pid: int
    start_time: float | None
    reason: str


@dataclass(frozen=True)
class RunFacts:
    """What is known about the run before the look."""

    marker: str
    shim: ProcessKey
    group: int
    roots: tuple[str, ...]  # real paths of the sandbox and the worktree
    remembered: frozenset[ProcessKey]  # descendants seen earlier
    protected_pids: frozenset[int]  # pid 0 and 1, this process and its ancestors
    protected_keys: frozenset[ProcessKey]  # identities that other live runs own
    path_until: float | None  # a re-check ignores path matches that started after this time
    logged: tuple["LoggedProcess", ...] = ()  # the processes the work log says the run started
    boot_id: str | None = None  # the identity of the boot that is running now


@dataclass(frozen=True)
class Attributed:
    """A process that belongs to the run, and why."""

    key: ProcessKey
    sources: frozenset[Source]


@dataclass(frozen=True)
class Attribution:
    """The result of one look: targets, path matches that must not be signalled, the ledger."""

    found: tuple[Attributed, ...]
    residual: tuple[ProcessKey, ...]
    remembered: frozenset[ProcessKey]
    unreadable: tuple[ProcessKey, ...] = ()  # later, unattributed, paths refused: not ruled out
    refusals: tuple[Refusal, ...] = ()  # logged processes that are alive and did not match


def attribute(rows: Iterable[ProcessRow], facts: RunFacts) -> Attribution:
    """Decide which of `rows` belong to the run described by `facts`."""
    candidates = [row for row in rows if not _protected(row, facts)]
    descendants = _descendants(candidates, facts)
    found: list[Attributed] = []
    residual: list[ProcessKey] = []
    unreadable: list[ProcessKey] = []
    for row in candidates:
        sources = _sources(row, facts, descendants)
        if _inside(row, facts.roots):
            if _path_may_attribute(row, facts):
                sources.add(Source.PATH)
            elif not sources:
                residual.append(row.key)
        elif row.paths_denied and not sources and _path_may_attribute(row, facts):
            unreadable.append(row.key)
        if sources:
            found.append(Attributed(row.key, frozenset(sources)))
    refusals = _logged_layer(candidates, facts, found)
    found.sort(key=lambda item: item.key.pid)
    keys = frozenset(item.key for item in found)
    return Attribution(
        tuple(found), tuple(residual), facts.remembered | keys, tuple(unreadable), refusals
    )


def _logged_layer(
    candidates: list[ProcessRow], facts: RunFacts, found: list[Attributed]
) -> tuple[Refusal, ...]:
    """Add the logged processes whose whole identity matches; return those that did not match.

    A pid that is no longer in the table asks for nothing. Every part of the identity must be
    known and equal: a missing boot id, an unreadable environment or a different process id is a
    refusal, never a signal.
    """
    by_pid = {row.key.pid: row for row in candidates}
    refusals: list[Refusal] = []
    for entry in facts.logged:
        row = by_pid.get(entry.pid)
        if row is None:
            continue
        reason = _logged_mismatch(entry, row, facts)
        if reason is not None:
            if all(item.key != row.key for item in found):  # one already signalled is not refused
                refusals.append(Refusal(entry.pid, entry.start_time, reason))
            continue
        for index, item in enumerate(found):
            if item.key == row.key:
                found[index] = Attributed(item.key, item.sources | {Source.LOGGED})
                break
        else:
            found.append(Attributed(row.key, frozenset({Source.LOGGED})))
    return tuple(refusals)


def _logged_mismatch(entry: LoggedProcess, row: ProcessRow, facts: RunFacts) -> str | None:
    """Return the first part of the identity that does not match, or None when all do."""
    if entry.start_time is None or row.key.start_time != entry.start_time:
        return "the start time differs"
    if entry.boot_id is None or facts.boot_id is None:
        return "the boot id is unknown"
    if entry.boot_id != facts.boot_id:
        return "the boot differs"
    if not row.environment_read:
        return "the environment could not be read"
    if row.process_id != entry.process_id:
        return "the process id differs"
    return None


def _protected(row: ProcessRow, facts: RunFacts) -> bool:
    """Return whether this process must never be attributed or signalled."""
    return row.key.pid in facts.protected_pids or row.key in facts.protected_keys


def _sources(row: ProcessRow, facts: RunFacts, descendants: set[int]) -> set[Source]:
    """Return the sources (a) to (c) that attribute the row."""
    sources: set[Source] = set()
    if row.pgid == facts.group:
        sources.add(Source.GROUP)
    if row.key in facts.remembered or row.key.pid in descendants:
        sources.add(Source.DESCENDANT)
    if row.marker == facts.marker:
        sources.add(Source.MARKER)
    return sources


def _descendants(rows: list[ProcessRow], facts: RunFacts) -> set[int]:
    """Return the pids whose parent chain leads to the shim or to a remembered process.

    A remembered process is a start of the chain by its key, so a reused pid starts none.
    """
    reached = {facts.shim.pid} | {row.key.pid for row in rows if row.key in facts.remembered}
    found: set[int] = set()
    changed = True
    while changed:
        changed = False
        for row in rows:
            if row.key.pid in found or row.key.start_time < facts.shim.start_time:
                continue
            if row.ppid in reached:
                found.add(row.key.pid)
                reached.add(row.key.pid)
                changed = True
    return found


def _inside(row: ProcessRow, roots: tuple[str, ...]) -> bool:
    """Return whether the cwd or any open file lies inside a root (whole path components)."""
    paths = (row.cwd, *row.open_paths)
    return any(path is not None and _within(path, root) for path in paths for root in roots)


def _within(path: str, root: str) -> bool:
    """Return whether `path` is `root` or lies below it, comparing whole components."""
    return path == root or path.startswith(root.rstrip("/") + "/")


def _path_may_attribute(row: ProcessRow, facts: RunFacts) -> bool:
    """Apply the guard: a path match counts only for a process that started with or after the shim.

    A re-check also ignores a process that started after the run was quarantined.
    """
    if row.key.start_time < facts.shim.start_time:
        return False
    return facts.path_until is None or row.key.start_time <= facts.path_until
