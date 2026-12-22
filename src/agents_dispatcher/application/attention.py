"""What waits for a person, read after the operation and put into its reply.

Today that is the runs held in quarantine. A reading that fails is told, never raised: the
operation is done, and its answer, such as the id of a started run, must still reach the caller.
"""

from collections.abc import Callable
from typing import Protocol

from agents_dispatcher.application.reply import MAX_WARNING_BYTES, AttentionItem, Notice
from agents_dispatcher.domain.run import RunId
from agents_dispatcher.domain.views import bounded_text

ATTENTION_TRUNCATED = "ATTENTION_TRUNCATED"
ATTENTION_UNAVAILABLE = "ATTENTION_UNAVAILABLE"
RUN_QUARANTINED = "RUN_QUARANTINED"


class HeldRuns(Protocol):
    """Read access to the runs held in quarantine."""

    def held(self, limit: int) -> tuple[tuple[RunId, ...], int]:
        """Return at most `limit` held runs, the oldest first, and how many are held."""
        ...


type Attention = tuple[tuple[AttentionItem, ...] | None, tuple[Notice, ...]]
"""The items, or None when they were not looked at, and the warnings of the reading."""


class AttentionReader(Protocol):
    """What a front end calls after an operation."""

    def read(self) -> Attention:
        """Return what waits for a person; never raise."""
        ...


class ReadAttention:
    """Reads the items each time it is asked, from a source built at that time."""

    def __init__(self, source: Callable[[], tuple[HeldRuns, int]]) -> None:
        """Keep how to reach the held runs and the most items a reply lists."""
        self._source = source

    def read(self) -> Attention:
        """Return the items, or None with the reason they could not be read."""
        try:
            runs, limit = self._source()
            held, total = runs.held(limit)
        except BaseException as error:  # noqa: BLE001 - an interrupt must not lose the answer
            reason = str(error) or type(error).__name__
            message = bounded_text(
                f"what waits for attention could not be read: {reason}", MAX_WARNING_BYTES
            )
            return None, (Notice(ATTENTION_UNAVAILABLE, message),)
        items = tuple(_item(run_id) for run_id in held)
        if total <= len(items):
            return items, ()
        message = f"{len(items)} of {total} items are shown"
        return items, (Notice(ATTENTION_TRUNCATED, message),)


def _item(run_id: RunId) -> AttentionItem:
    """Return the item of a held run."""
    value = run_id.value
    return AttentionItem(
        id=f"quarantine:{value}",
        code=RUN_QUARANTINED,
        message=f"run {value} is held in quarantine",
        remedy=f"agentsd quarantine resolve {value}",
    )
