"""Listing the runs the store knows: the newest first, filtered, and always bounded."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from agents_dispatcher.domain.routing import TaskMode
from agents_dispatcher.domain.run import RunId, RunState, TerminalReason
from agents_dispatcher.domain.views import bounded_text


class ListLimitError(ValueError):
    """The limit asked for is outside what the settings allow."""


@dataclass(frozen=True, slots=True)
class ListedRun:
    """One stored run as a list shows it: what it was asked, where it stands, and when."""

    run_id: RunId
    task: str
    task_type: str | None
    mode: TaskMode
    provider: str
    state: RunState
    reason: TerminalReason | None
    branch: str | None
    accepted_at: float
    finished_at: float | None
    caller_ref: str | None = None


@dataclass(frozen=True, slots=True)
class RunListQuery:
    """Which runs to read: at most `limit`, newest first, each filter given must match."""

    limit: int
    state: RunState | None = None
    provider: str | None = None
    task_type: str | None = None
    caller_ref: str | None = None


class RunLister(Protocol):
    """Read access to the stored runs in time order."""

    def recent(self, query: RunListQuery) -> tuple[ListedRun, ...]:
        """Return the runs that match, newest accepted first, at most `query.limit` of them."""
        ...


@dataclass(frozen=True, slots=True)
class RunListing:
    """The answer of a list: the runs shown, the limit used, and whether more runs exist."""

    runs: tuple[ListedRun, ...]
    limit: int
    truncated: bool


class ListRuns:
    """Lists runs; it only reads."""

    def __init__(
        self, *, lister: RunLister, summary_bytes: int, default_items: int, max_items: int
    ) -> None:
        """Keep the reader and the settings bounds: task text, default and largest limit."""
        self._lister = lister
        self._summary_bytes = summary_bytes
        self._default_items = default_items
        self._max_items = max_items

    def recent(
        self,
        *,
        state: RunState | None = None,
        provider: str | None = None,
        task_type: str | None = None,
        caller_ref: str | None = None,
        limit: int | None = None,
    ) -> RunListing:
        """Return the newest runs that match; raise `ListLimitError` for a limit out of bounds."""
        used = self._default_items if limit is None else limit
        if not 1 <= used <= self._max_items:
            message = f"limit must be between 1 and {self._max_items}, got {used}"
            raise ListLimitError(message)
        query = RunListQuery(
            limit=used + 1,
            state=state,
            provider=provider,
            task_type=task_type,
            caller_ref=caller_ref,
        )
        found = self._lister.recent(query)
        shown = tuple(self._bounded(run) for run in found[:used])
        return RunListing(runs=shown, limit=used, truncated=len(found) > used)

    def _bounded(self, run: ListedRun) -> ListedRun:
        """Return the run with its task cut to the public summary bound."""
        return ListedRun(
            run_id=run.run_id,
            task=bounded_text(run.task, self._summary_bytes),
            task_type=run.task_type,
            mode=run.mode,
            provider=run.provider,
            state=run.state,
            reason=run.reason,
            branch=run.branch,
            accepted_at=run.accepted_at,
            finished_at=run.finished_at,
            caller_ref=run.caller_ref,
        )


class RunListingService(Protocol):
    """What a front end calls to list runs."""

    def recent(
        self,
        *,
        state: RunState | None = None,
        provider: str | None = None,
        task_type: str | None = None,
        caller_ref: str | None = None,
        limit: int | None = None,
    ) -> RunListing:
        """Return the newest runs that match."""
        ...


RunListingFactory = Callable[[], RunListingService]
