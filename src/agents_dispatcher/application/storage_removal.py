"""Removes what the report lists as due: run folders and the inspector's left-over scratch.

Each thing is judged again just before it goes, because a run can change between the list and the
removal. The only copy of a result is never removed here.
"""

from collections.abc import Callable
from dataclasses import replace
from typing import Protocol

from agents_dispatcher.application.cleanup_notes import added_notes
from agents_dispatcher.application.errors import RunStoreError, WorkLogError, WorkspaceError
from agents_dispatcher.application.storage_report import (
    LEFTOVERS,
    FoundRun,
    ReportItem,
    StorageInventory,
    StoragePolicy,
    StorageReport,
    build_report,
    run_items,
    with_items,
)
from agents_dispatcher.domain.retention import Because, DataKind, Sighting, Timeline
from agents_dispatcher.domain.run import RunId

REMOVED = "removed"
FAILED = "failed"
_FOLDER_KINDS = (DataKind.DIAGNOSTICS.value, DataKind.SANDBOX.value, LEFTOVERS)
_TAKEN_BY = (DataKind.SANDBOX.value, LEFTOVERS)  # the item that stands for one removal of a run


# What a removal can end with; each fails its own item, so the rest is still done and told.
_REMOVAL_ERRORS = (WorkspaceError, RunStoreError, WorkLogError, UnicodeError, OSError)


class RemovableInventory(StorageInventory, Protocol):
    """An inventory that can look at one run again."""

    def take_run(self, run_id: RunId) -> tuple[FoundRun | None, tuple[Sighting, ...]]:
        """Return the run as it is now, None without a row, and the sightings."""
        ...


class FolderRemover(Protocol):
    """Removes what a run or the inspector left on disk."""

    def remove_folder(self, run_id: RunId) -> bool:
        """Remove the folder and the worktree record; False while a process holds the run."""
        ...

    def remove_scratch(self, path: str) -> None:
        """Remove one scratch folder of the inspector."""
        ...


class StorageRemoval(Protocol):
    """Removes what is due."""

    def apply(self) -> StorageReport:
        """Return the report with what was done."""
        ...


StorageRemovalFactory = Callable[[float | None], StorageRemoval]
"""Builds the removal; the argument shortens the times of the settings for one call."""


class ApplyStorage:
    """Looks, judges, and removes what is due and can be removed today."""

    def __init__(
        self,
        inventory: RemovableInventory,
        remover: FolderRemover,
        policy: StoragePolicy,
        now: Callable[[], float],
    ) -> None:
        """Keep where to look, what removes, how old things must be and the wall clock."""
        self._inventory = inventory
        self._remover = remover
        self._policy = policy
        self._now = now

    def apply(self) -> StorageReport:
        """Return the report with what was done to each thing."""
        report = build_report(self._inventory.take(), self._policy, self._now())
        done: dict[RunId, list[ReportItem]] = {}
        items: list[ReportItem] = []
        for item in report.items:
            if item.gc_removes and item.kind in _TAKEN_BY:
                if item.run_id is not None:
                    done[item.run_id] = self._folder(item.run_id)
            elif item.gc_removes and item.scratch and item.path is not None:
                item = self._scratch(item, item.path)  # noqa: PLW2901 - the item after the removal
            items.append(item)
        return with_items(report, _merged(items, done))

    def _folder(self, run_id: RunId) -> list[ReportItem]:
        """Judge the run as it is now and remove its folder; return its folder items."""
        try:
            found, seen = self._inventory.take_run(run_id)
            if found is None:
                return []
            fresh = [
                item
                for item in run_items(found, Timeline(seen), self._policy, self._now())
                if item.kind in _FOLDER_KINDS
            ]
            if not fresh:  # nothing is listed any more: another cleanup finished it
                return []
            if not fresh[-1].gc_removes:
                return fresh
            if not self._remover.remove_folder(run_id):
                held = Because.IN_USE
                return [
                    replace(item, removable=False, because=held, gc_removes=False) for item in fresh
                ]
        except _REMOVAL_ERRORS as error:
            return [ReportItem.failure(run_id, _why(error))]
        return [replace(item, outcome=REMOVED) for item in fresh]

    def _scratch(self, item: ReportItem, path: str) -> ReportItem:
        try:
            self._remover.remove_scratch(path)
        except _REMOVAL_ERRORS as error:
            return replace(item, outcome=FAILED, error=_why(error))
        return replace(item, outcome=REMOVED)


def _why(error: Exception) -> str:
    """Return the message with the notes on it: they name what could not be unlocked."""
    return "; ".join((str(error), *added_notes(error)))


def _merged(items: list[ReportItem], done: dict[RunId, list[ReportItem]]) -> list[ReportItem]:
    """Put what became of each run folder in place of what was listed for it."""
    merged: list[ReportItem] = []
    for item in items:
        if item.run_id not in done or item.kind not in _FOLDER_KINDS:
            merged.append(item)
            continue
        became = done[item.run_id]
        failed = [other for other in became if other.outcome == FAILED]
        same = [other for other in became if other.kind == item.kind]
        if failed:
            merged.append(replace(item, outcome=FAILED, error=failed[0].error))
        elif same:
            merged.append(same[0])
        else:  # gone since it was listed
            merged.append(replace(item, outcome=REMOVED))
    return merged
