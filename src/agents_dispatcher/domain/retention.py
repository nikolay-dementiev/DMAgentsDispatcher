"""When what a run left may go: one rule for the preview, the removal and the automatic pass.

An age is verified elapsed time, summed over the gaps between the times the account was seen. In
one boot a gap is what the continuous clock says, and the wall clock is not looked at. Across a
reboot it is the uptime, or the wall difference up to one day when that is longer. So a clock that
jumps adds nothing within a boot and at most a day across one.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum
from itertools import pairwise

from agents_dispatcher.domain.routing import TaskMode
from agents_dispatcher.domain.run import RunState

WALL_CAP_S = 86400.0
CLOCK_SET_S = 300.0


@dataclass(frozen=True)
class Sighting:
    """One time the account was seen: the wall clock, the boot and its continuous clock."""

    wall_s: float
    boot_id: str | None
    continuous_s: float
    number: int = field(default=0, compare=False)  # its order in the store; 0 before it is stored


@dataclass(frozen=True)
class FileState:
    """A file as one look saw it; any difference makes it another file."""

    path: str  # relative to the log folder
    inode: int
    size: int
    mtime_ns: int


class KeptReason(Enum):
    """Why the folder of a run was kept when the run ended."""

    PROCESSES = "processes"
    OUTPUT_UNREAD = "output_unread"
    NOT_DELIVERED = "not_delivered"
    ORPHANED = "orphaned"


class DataKind(Enum):
    """The kinds of data of a run that expire, each after its own time."""

    TEXT = "task and report"
    DIAGNOSTICS = "diagnostics"
    SANDBOX = "folder"


class Because(Enum):
    """Why something goes or stays."""

    EXPIRED = "expired"
    NOT_YET = "not_yet"
    FOREVER = "forever"
    ONLY_COPY = "only_copy"
    QUARANTINED = "quarantined"
    NOT_ENDED = "not_ended"
    NO_END_TIME = "no_end_time"
    END_IN_FUTURE = "end_in_future"
    ABSENCE_UNVERIFIED = "absence_unverified"
    NO_AGE = "no_age"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Ages:
    """How old each kind must be; `rescue_s` is None for an only copy that is kept forever."""

    text_s: float
    diagnostics_s: float
    sandbox_s: float
    rescue_s: float | None


@dataclass(frozen=True)
class RunFacts:
    """What the rule reads of a run: its row, and whether its folder is there."""

    state: RunState
    mode: TaskMode
    finished_at: float | None
    released_at: float | None
    absence_verified_at: float | None
    result_branch: str | None
    kept_reason: KeptReason | None
    folder_present: bool


@dataclass(frozen=True)
class Verdict:
    """Goes or stays, why, and the earliest time it could go when only age is missing."""

    removable: bool
    because: Because
    not_before: float | None = None


def gap_s(earlier: Sighting, later: Sighting) -> float:
    """Return the verified time between two sightings, written in this order.

    With an unknown boot on either side the two may be of one boot, so only the wall part counts.
    """
    known = earlier.boot_id is not None and later.boot_id is not None
    if known and earlier.boot_id == later.boot_id:
        return max(0.0, later.continuous_s - earlier.continuous_s)
    wall = min(max(0.0, later.wall_s - earlier.wall_s), WALL_CAP_S)
    return max(wall, later.continuous_s) if known else wall


def sighting_due(last: Sighting | None, now: Sighting, interval_s: float) -> bool:
    """Say whether `now` is to be written: an interval has passed, or the clock was set.

    Any step back is recorded: an end stamped before the last row would otherwise be counted from
    an older one.
    """
    if last is None or now.wall_s < last.wall_s or gap_s(last, now) >= interval_s:
        return True
    if last.boot_id is None or last.boot_id != now.boot_id:
        return False
    drift = (now.wall_s - last.wall_s) - (now.continuous_s - last.continuous_s)
    return abs(drift) > CLOCK_SET_S


def verified_age(since: float, seen: Sequence[Sighting]) -> float | None:
    """Return the age of what ended at wall time `since`; None when there is no sighting at all.

    `seen` is in the order of writing. The age counts from the last one not later than the end.
    Every end writes its own sighting, so when there is none the end is older than the table, and
    the age counts from the first one.
    """
    if not seen:
        return None
    before = [index for index, sighting in enumerate(seen) if sighting.wall_s <= since]
    start = before[-1] if before else 0
    return sum((gap_s(*pair) for pair in pairwise(seen[start:])), 0.0)


def seen_age(first_seen: int | None, seen: Sequence[Sighting]) -> float | None:
    """Return the verified age of a file first seen when row `first_seen` was the newest.

    It counts from the first row written after that: the one that stood then can be a whole
    interval older than the file. `None` for `first_seen` is a file not yet noted. Without any
    row nothing has an age.
    """
    if not seen:
        return None
    if first_seen is None:
        return 0.0
    later = [index for index, sighting in enumerate(seen) if sighting.number > first_seen]
    return sum((gap_s(*pair) for pair in pairwise(seen[later[0] :])), 0.0) if later else 0.0


def judge_file(
    written_at: float,
    first_seen: int | None,
    needed: float,
    seen: Sequence[Sighting],
    now: float,
) -> Verdict:
    """Return whether a file may be removed: old enough by the wall clock and by verified time."""
    if written_at > now:
        return Verdict(removable=False, because=Because.END_IN_FUTURE)
    age = seen_age(first_seen, seen)
    if age is None:
        return Verdict(removable=False, because=Because.NO_AGE)
    missing = max(needed - age, needed - (now - written_at))
    if missing > 0:
        return Verdict(removable=False, because=Because.NOT_YET, not_before=now + missing)
    return Verdict(removable=True, because=Because.EXPIRED)


def only_copy(facts: RunFacts) -> bool:
    """Say whether the folder may hold work that exists nowhere else; doubt says it does."""
    return (
        facts.mode is TaskMode.WRITE
        and facts.result_branch is None
        and facts.folder_present
        and facts.kept_reason is not KeptReason.OUTPUT_UNREAD
    )


def judge(
    kind: DataKind, facts: RunFacts, ages: Ages, seen: Sequence[Sighting], now: float
) -> Verdict:
    """Return whether this kind of data of the run may be removed, and why; `now` is wall time."""
    held = _held(facts)
    if held is not None:
        return Verdict(removable=False, because=held)
    needed: float | None = {
        DataKind.TEXT: ages.text_s,
        DataKind.DIAGNOSTICS: ages.diagnostics_s,
        DataKind.SANDBOX: ages.sandbox_s,
    }[kind]
    if only_copy(facts):
        if kind is DataKind.TEXT:
            return Verdict(removable=False, because=Because.ONLY_COPY)
        if kind is DataKind.SANDBOX:
            needed = ages.rescue_s
    if needed is None:
        return Verdict(removable=False, because=Because.FOREVER)
    return _by_age(needed, facts, seen, now)


def _held(facts: RunFacts) -> Because | None:
    """Return what keeps the whole run whatever its age, or None."""
    if facts.state is RunState.QUARANTINED:
        return Because.QUARANTINED
    if facts.state is not RunState.TERMINAL:
        return Because.NOT_ENDED
    if facts.released_at is not None and facts.absence_verified_at is None:
        return Because.ABSENCE_UNVERIFIED
    return None


def _by_age(needed: float, facts: RunFacts, seen: Sequence[Sighting], now: float) -> Verdict:
    """Judge by the verified age since the run ended, or since it was shown to be gone."""
    since = facts.finished_at if facts.released_at is None else facts.absence_verified_at
    if since is None:
        return Verdict(removable=False, because=Because.NO_END_TIME)
    if since > now:
        return Verdict(removable=False, because=Because.END_IN_FUTURE)
    age = verified_age(since, seen)
    if age is None:
        return Verdict(removable=False, because=Because.NO_AGE)
    if age < needed:
        return Verdict(removable=False, because=Because.NOT_YET, not_before=now + needed - age)
    return Verdict(removable=True, because=Because.EXPIRED)
