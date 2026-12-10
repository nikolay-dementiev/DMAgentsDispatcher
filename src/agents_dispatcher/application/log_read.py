"""Reading the work log back: the query, the line decoding and what an answer keeps.

Pure rules, no files. The adapter that lists and opens the files decodes each line and feeds each
record to a `Collector`, which keeps the last `limit` matches by time and never holds more
than `answer_bytes` of lines. A line is judged alone: a damaged one never hides its neighbours.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from agents_dispatcher.application.errors import StartCancelledError, UnknownRunError
from agents_dispatcher.domain.run import RunId

MAX_PLACES = 20  # how many places of damaged lines an answer names; the count is always whole


class LogQueryError(ValueError):
    """The question asked of the log is not a valid one."""


class LogReadCancelledError(StartCancelledError):
    """The caller gave up on the read, or the server is stopping; the answer is not wanted."""


class LogUnreadableError(Exception):
    """A work log file or folder exists but cannot be read; the message names it."""


@dataclass(frozen=True, slots=True)
class LogQuery:
    """What to read: matches combine with AND; times are epoch seconds, `until` is excluded."""

    limit: int
    since: float | None
    until: float | None
    component: str | None
    run_id: str | None
    answer_bytes: int


@dataclass(frozen=True, slots=True)
class DecodedRecord:
    """A record of version 1: the members the filters need, and the record as it was written."""

    time: float
    component: str | None
    record: dict[str, object]


@dataclass(slots=True)
class Problems:
    """How many lines had a problem and where the first of them are."""

    count: int = 0
    where: list[str] = field(default_factory=list)

    def add(self, place: str) -> None:
        """Count one problem and keep its place while there is room."""
        self.count += 1
        if len(self.where) < MAX_PLACES:
            self.where.append(place)


@dataclass(frozen=True, slots=True)
class LogAnswer:
    """What a read of the log found, and everything it has to say about what it could not show."""

    records: tuple["HeldRecord", ...]
    truncated: bool
    bytes_bound_hit: bool
    damaged: Problems
    unknown_version: Problems
    notes: tuple[str, ...]
    files_listed: int


class LogSource(Protocol):
    """Read access to the work log files."""

    def read(self, query: LogQuery, cancelled: Callable[[], bool]) -> LogAnswer:
        """Return the answer to `query`; a file that cannot be read is `LogUnreadableError`.

        `cancelled` is looked at between files; when it is true the read ends with
        `LogReadCancelledError`.
        """
        ...


def parse_instant(text: str) -> float:
    """Read an ISO 8601 time that carries its zone (`Z` or an offset) as epoch seconds."""
    instant = instant_of(text)
    if instant is None:
        message = f"{text!r} is not an ISO 8601 time with a zone (for example 2026-12-02T09:30:00Z)"
        raise LogQueryError(message)
    return instant


_INSTANT = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(\.\d{1,9})?(?:(Z)|([+-])(\d{2}):(\d{2}))",
    re.ASCII,
)
_FEBRUARY = 2
_MONTHS = 12
_LAST_HOUR, _LAST_MINUTE, _LAST_SECOND = 23, 59, 59
_DAYS_BEFORE_MONTH = (0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334)


def _is_leap(year: int) -> bool:
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def _days_since_epoch(year: int, month: int, day: int) -> int:
    """Return the days from 1970-01-01 to the given proleptic Gregorian date."""
    years = year - 1970
    leaps = (year - 1) // 4 - (year - 1) // 100 + (year - 1) // 400 - 477
    days = years * 365 + leaps + _DAYS_BEFORE_MONTH[month - 1] + day - 1
    return days + 1 if month > _FEBRUARY and _is_leap(year) else days


def instant_of(text: str) -> float | None:
    """Return the epoch seconds of a time with a zone, or None for anything else.

    Pure arithmetic: the inner layers hold no clock and no calendar library.
    """
    found = _INSTANT.fullmatch(text)
    if found is None:
        return None
    year, month, day, hour, minute, second = (int(found[number]) for number in range(1, 7))
    month_days = (31, 29 if _is_leap(year) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
    if not (year >= 1 and 1 <= month <= _MONTHS and 1 <= day <= month_days[month - 1]):
        return None
    if hour > _LAST_HOUR or minute > _LAST_MINUTE or second > _LAST_SECOND:
        return None
    offset_h, offset_m = int(found[10] or 0), int(found[11] or 0)
    if offset_h > _LAST_HOUR or offset_m > _LAST_MINUTE:
        return None
    offset = (offset_h * 3600 + offset_m * 60) * (-1 if found[9] == "-" else 1)
    seconds = _days_since_epoch(year, month, day) * 86400 + hour * 3600 + minute * 60 + second
    return seconds + float(found[7] or 0) - offset


@dataclass(frozen=True, slots=True)
class HeldRecord:
    """A record kept for the answer, with what orders it among records of the same time."""

    time: float
    component: str | None
    record: dict[str, object]
    order: tuple[str, int]
    line: int
    size: int


def _key(held: HeldRecord) -> tuple[float, tuple[str, int], int]:
    """Order by time, then the older file (a lower `order`), then the position in the file."""
    return held.time, held.order, held.line


class Collector:
    """Keeps the matching records the answer needs and tells which files are worth reading."""

    def __init__(self, query: LogQuery) -> None:
        """Start empty for `query`."""
        self._query = query
        self._held: list[HeldRecord] = []
        self._bytes = 0
        self._older = False  # an older match was dropped by the byte bound
        self._bytes_dropped = False  # ... and it was one the answer would have shown

    @property
    def truncated(self) -> bool:
        """Whether older matching records exist than the answer holds."""
        return len(self._held) > self._query.limit or self._older

    @property
    def bytes_bound_hit(self) -> bool:
        """Whether the byte bound, and not only the limit, left records out."""
        return self._bytes_dropped

    def result(self) -> tuple[HeldRecord, ...]:
        """Return the last `limit` records, oldest first."""
        return tuple(self._held[-self._query.limit :])

    def wants(self, mtime: float) -> bool:
        """Whether a file last changed at `mtime` can hold a record the answer still needs.

        A record is stamped before it is written and a rename keeps the change time, so a file
        last changed before the oldest record held, or before `since`, holds nothing newer.
        """
        if self._query.since is not None and mtime < self._query.since:
            return False
        floor = self._floor()
        return floor is None or mtime >= floor

    def offer(self, decoded: DecodedRecord, order: tuple[str, int], line: int, size: int) -> None:
        """Keep a record if it matches; drop the oldest held ones past the limit or the bound."""
        query = self._query
        if query.since is not None and decoded.time < query.since:
            return
        if query.until is not None and decoded.time >= query.until:
            return
        if query.component is not None and decoded.component != query.component:
            return
        held = HeldRecord(decoded.time, decoded.component, decoded.record, order, line, size)
        if self.truncated and self._held and _key(held) < _key(self._held[0]):
            return
        position = len(self._held)
        while position > 0 and _key(self._held[position - 1]) > _key(held):
            position -= 1
        self._held.insert(position, held)
        self._bytes += size
        while len(self._held) > self._query.limit + 1:
            self._bytes -= self._held.pop(0).size
        while self._window_bytes() > self._query.answer_bytes and self._held:
            window_record = len(self._held) <= self._query.limit
            self._bytes -= self._held.pop(0).size
            self._older = True
            self._bytes_dropped = self._bytes_dropped or window_record

    def _window_bytes(self) -> int:
        """Return the bytes of the records the answer would show: the extra one is not counted."""
        extra = self._held[0].size if len(self._held) > self._query.limit else 0
        return self._bytes - extra

    def _floor(self) -> float | None:
        """Return the time of the oldest record held once the answer is full, else None."""
        full = self.truncated
        return self._held[0].time if full and self._held else None


class RunDirectory(Protocol):
    """Whether the run store has heard of a run."""

    def knows(self, run_id: RunId) -> bool:
        """Return True when the store holds the run."""
        ...


@dataclass(frozen=True, slots=True)
class LogResult:
    """The answer and the limit it was read with."""

    answer: LogAnswer
    limit: int


class LogReading(Protocol):
    """What a front end calls to read the work log."""

    def read(  # noqa: PLR0913 - the filters of one question and the cancel check
        self,
        *,
        run_id: RunId | None = None,
        since: float | None = None,
        until: float | None = None,
        component: str | None = None,
        limit: int | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> LogResult:
        """Return the matching records, the last `limit` of them, oldest first."""
        ...


LogReadingFactory = Callable[[], LogReading]


def _never() -> bool:
    """Report that nobody cancels."""
    return False


class ReadLog:
    """Reads the work log; it only reads, and the run store is asked only for a run with no file."""

    def __init__(
        self,
        *,
        source: LogSource,
        runs: RunDirectory,
        default_items: int,
        max_items: int,
        answer_bytes: int,
    ) -> None:
        """Keep the source, the run directory and the settings bounds."""
        self._source = source
        self._runs = runs
        self._default_items = default_items
        self._max_items = max_items
        self._answer_bytes = answer_bytes

    def read(  # noqa: PLR0913 - the filters of one question and the cancel check
        self,
        *,
        run_id: RunId | None = None,
        since: float | None = None,
        until: float | None = None,
        component: str | None = None,
        limit: int | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> LogResult:
        """Return the answer; `LogQueryError` for a bad question, `UnknownRunError` for no run."""
        used = self._default_items if limit is None else limit
        if not 1 <= used <= self._max_items:
            message = f"limit must be between 1 and {self._max_items}, got {used}"
            raise LogQueryError(message)
        if component is not None and not component:
            message = "component must not be empty"
            raise LogQueryError(message)
        if since is not None and until is not None and since >= until:
            message = "the window is empty: since must be before until"
            raise LogQueryError(message)
        query = LogQuery(
            limit=used,
            since=since,
            until=until,
            component=component,
            run_id=None if run_id is None else run_id.value,
            answer_bytes=self._answer_bytes,
        )
        answer = self._source.read(query, cancelled or _never)
        if run_id is not None and answer.files_listed == 0 and not self._runs.knows(run_id):
            message = f"no run has the id {run_id.value}"
            raise UnknownRunError(message)
        return LogResult(answer, used)
