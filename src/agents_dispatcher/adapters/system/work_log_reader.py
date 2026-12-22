"""Reads the work log files back for `agentsd log`, without a lock and without writing anything.

The files are listed, read once each (by inode, so a rotation that renames a file mid-read neither
doubles nor loses its records), and listed again until a listing shows nothing new. Newest files are
read first; once the answer is full, a file last changed before the oldest record held is not
opened. A reader never takes the append lock: a writer that cannot write stops runs, so nothing
here may hold it, and nothing is formatted or printed until the reading has ended.
"""

import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import BinaryIO

from agents_dispatcher.adapters.system.work_log_decoding import LineVerdict, decode_line
from agents_dispatcher.adapters.system.work_log_listing import (
    Listing,
    LogFile,
    daily_files,
    open_regular,
    run_files,
)
from agents_dispatcher.application.log_read import (
    Collector,
    DecodedRecord,
    LogAnswer,
    LogQuery,
    LogReadCancelledError,
    LogUnreadableError,
    Problems,
)

_ROUNDS = 4  # the first listing and up to three more that look for files a rotation moved
_CHUNK = 65536
_CANCEL_EVERY = 1024  # lines between looks at the cancel check inside one file
_PEEK = 4096
_MAX_NOTES = 50
_NOTE_CHARS = 1024


class _Notes:
    """What the answer tells besides records: no repeats, bounded."""

    def __init__(self) -> None:
        """Start with nothing told."""
        self._plain: tuple[str, ...] = ()
        self._critical: tuple[str, ...] = ()
        self._left_out = False

    @property
    def items(self) -> tuple[str, ...]:
        """Return what is told: the bounded notes, the left-out marker, then the critical ones."""
        marker = ("more notes were left out",) if self._left_out else ()
        return (*self._plain, *marker, *self._critical)

    def add(self, note: str, *, critical: bool = False) -> None:
        """Tell `note` once; past the bound, say that more were left out.

        A critical note (records may be missing or undelivered) is never left out for the sake of
        the others, so the answer cannot look complete when it is not.
        """
        text = note[:_NOTE_CHARS]
        if text in self._plain or text in self._critical:
            return
        if critical:
            self._critical = (*self._critical, text)
        elif len(self._plain) < _MAX_NOTES:
            self._plain = (*self._plain, text)
        else:
            self._left_out = True

    def extend(self, notes: tuple[str, ...]) -> None:
        """Tell each of `notes`."""
        for note in notes:
            self.add(note)


def _not_cancelled() -> bool:
    """Report that nobody cancels, for a read nobody can cancel."""
    return False


class FileLogReader:
    """Implements `LogSource` over the work log folder and the outbox folder of the account."""

    def __init__(self, directory: str, outbox_directory: str) -> None:
        """Remember where the log files and the outbox of the account are."""
        self._directory = directory
        self._outbox = outbox_directory

    def read(self, query: LogQuery, cancelled: Callable[[], bool] = _not_cancelled) -> LogAnswer:
        """Return the answer to `query`; a file that cannot be read is `LogUnreadableError`."""
        collector = Collector(query)
        damaged = Problems()
        unknown = Problems()
        notes = _Notes()
        state: dict[tuple[int, int], _Progress] = {}
        listed = 0
        settled = False
        for _ in range(_ROUNDS):
            listing = self._listing(query)
            notes.extend(listing.notes)
            fresh = [item for item in listing.files if _is_fresh(item, state.get(item.identity))]
            if not fresh:
                settled = True
                break
            listed = max(listed, len(listing.files))
            for item in reversed(fresh):
                if cancelled():
                    message = "the log read was cancelled"
                    raise LogReadCancelledError(message)
                if collector.wants(item.mtime) and not _too_new(item, query):
                    _read_file(
                        item,
                        collector,
                        query.answer_bytes,
                        (damaged, unknown, notes),
                        state,
                        cancelled,
                    )
                else:
                    state.setdefault(item.identity, _Progress()).skipped_mtime = item.mtime
        for progress in state.values():  # only now: a later listing may have found the rest
            if progress.cut_off is not None:
                notes.add(f"{progress.cut_off} ends with a record that was cut off: not shown")
        if not settled:
            notes.add(
                "the log changed while it was read: some records may be missing", critical=True
            )
        if query.run_id is not None:
            self._delivery_notes(query.run_id, notes)
        return LogAnswer(
            records=collector.result(),
            truncated=collector.truncated,
            bytes_bound_hit=collector.bytes_bound_hit,
            damaged=damaged,
            unknown_version=unknown,
            notes=notes.items,
            files_listed=listed,
        )

    def _listing(self, query: LogQuery) -> Listing:
        """List the files of the source the query names."""
        if query.run_id is None:
            return daily_files(self._directory)
        return run_files(self._directory, query.run_id)

    def _delivery_notes(self, run_id: str, notes: _Notes) -> None:
        """Say when records of the run could not be delivered or are still held in the outbox."""
        if not self._outbox:
            return
        folder = Path(self._outbox)
        gap = _peek(folder / f"{run_id}.gap", notes)
        if gap is not None:
            text = "; ".join(part for part in gap[0].splitlines() if part.strip())
            notes.add(
                f"records of this run could not be delivered to the log: {text}", critical=True
            )
        held = _peek(folder / f"{run_id}.outbox", notes)
        if held is not None and held[1] > 0:
            notes.add(
                f"records of this run are held in the outbox ({held[1]} bytes) and are not shown",
                critical=True,
            )


def _too_new(item: LogFile, query: LogQuery) -> bool:
    """Whether a daily file is dated so late that nothing in it can be before `until`.

    The name carries the local date of the writer's zone, at most 14 hours from UTC, so a file
    dated more than one day after the UTC date of `until` holds only later records.
    """
    if query.until is None or not item.order[0]:
        return False
    try:
        until_day = datetime.fromtimestamp(query.until, tz=UTC).date()
        return item.order[0] > (until_day + timedelta(days=1)).isoformat()
    except (OverflowError, ValueError):
        return False  # a time at the end of the calendar has no later day: nothing is too new


def _peek(path: Path, notes: _Notes) -> tuple[str, int] | None:
    """Return the first bytes of a file and its size, None when it does not exist."""
    try:
        opened = open_regular(path)
    except LogUnreadableError as error:
        notes.add(str(error))
        return None
    if opened is None:
        _tell_refused(path, notes)
        return None
    descriptor, status = opened
    try:
        with os.fdopen(descriptor, "rb") as handle:
            return handle.read(_PEEK).decode("utf-8", errors="replace"), status.st_size
    except OSError as error:
        notes.add(f"cannot read {path}: {error}")
        return None


def _tell_refused(path: Path, notes: _Notes) -> None:
    """Say so when a name that is still there was not opened: a link, a pipe or the like."""
    if os.path.lexists(path):
        notes.add(f"{path} is not a regular file: skipped")


@dataclass(slots=True)
class _Progress:
    """What was read of one file: where the next unread line starts and what size was seen.

    A file that grows is read again from `offset`; a last line without its line feed is not
    counted, so it is read again from its start once it is finished; `cut_off` names the file
    while it has such a line. `skipped_mtime` is the change time at which the stop rule passed
    the file over.
    """

    offset: int = 0
    lines: int = 0
    seen: int = 0
    skipped_mtime: float | None = None
    cut_off: str | None = None


def _is_fresh(item: LogFile, progress: _Progress | None) -> bool:
    """Whether a listed file has something not yet read, or was passed over and has changed."""
    if progress is None:
        return True
    if progress.skipped_mtime is not None:
        return item.mtime > progress.skipped_mtime
    return item.size > progress.seen


def _read_file(  # noqa: PLR0913, PLR0917 - one file, its records, its notes and the cancel check
    item: LogFile,
    collector: Collector,
    max_line: int,
    problems: tuple[Problems, Problems, _Notes],
    state: dict[tuple[int, int], _Progress],
    cancelled: Callable[[], bool],
) -> None:
    """Offer the records of one file that were not offered yet, as it is when opened.

    A rotation can swap the file behind a listed name before the open, so the file read is
    identified by what was opened, never by what was listed. A file seen before is read on from
    where it was left, so a writer that appended and rotated meanwhile loses nothing.
    """
    damaged, unknown, notes = problems
    handle_status = open_regular(item.path)
    if handle_status is None:
        _tell_refused(item.path, notes)
        return
    descriptor, status = handle_status
    progress = state.setdefault((status.st_dev, status.st_ino), _Progress())
    progress.skipped_mtime = None
    if status.st_size <= progress.seen:
        os.close(descriptor)
        return
    name = item.path.name
    progress.cut_off = None
    try:
        with os.fdopen(descriptor, "rb") as handle:
            handle.seek(progress.offset)
            size = status.st_size - progress.offset
            for raw, finished, used in _lines(handle, size, max_line):
                number = progress.lines + 1
                if number % _CANCEL_EVERY == 0 and cancelled():
                    message = "the log read was cancelled"
                    raise LogReadCancelledError(message)
                if not finished:
                    progress.cut_off = name
                    break
                progress.offset += used
                progress.lines = number
                if raw is None:
                    damaged.add(f"{name} line {number} (too long)")
                    continue
                decoded = decode_line(raw)
                if isinstance(decoded, DecodedRecord):
                    collector.offer(decoded, item.order, number, len(raw))
                elif decoded is LineVerdict.UNKNOWN_VERSION:
                    unknown.add(f"{name} line {number}")
                else:
                    damaged.add(f"{name} line {number}")
            progress.seen = status.st_size
    except OSError as error:
        message = f"cannot read {item.path}: {error}"
        raise LogUnreadableError(message) from error


def _lines(handle: BinaryIO, size: int, max_line: int) -> Iterator[tuple[bytes | None, bool, int]]:
    """Yield `(line, finished, used)` for the next `size` bytes; `None` for a line over the bound.

    `used` is how many bytes the line took, its line feed included. `finished` is False for a
    last line that has no line feed: a record cut off. Only `size` bytes are read, so what a
    writer appends meanwhile is left for the next read.
    """
    consumed = 0
    while consumed < size:
        raw = handle.readline(min(max_line + 1, size - consumed))
        if not raw:
            return
        taken = len(raw)
        consumed += taken
        if raw.endswith(b"\n"):
            yield raw[:-1], True, taken
        elif consumed >= size:
            yield raw, False, taken
        else:
            skipped = _skip_rest_of_line(handle, size - consumed)
            consumed += skipped
            yield None, True, taken + skipped


def _skip_rest_of_line(handle: BinaryIO, room: int) -> int:
    """Read on to the end of the line without holding it; return how many bytes that took."""
    skipped = 0
    while skipped < room:
        chunk = handle.readline(min(_CHUNK, room - skipped))
        if not chunk:
            break
        skipped += len(chunk)
        if chunk.endswith(b"\n"):
            break
    return skipped
