"""A cleanup observer that keeps what it is told and can be made to fail."""

from collections.abc import Sequence

from agents_dispatcher.application.errors import DecisionLogError
from agents_dispatcher.application.ports import Sighting, SignalResult
from agents_dispatcher.domain.attribution import Refusal
from agents_dispatcher.domain.process import ProcessKey


class SpyCleanupObserver:
    """Keeps every sighting, signal and refusal; with `broken` set, every write fails."""

    def __init__(self, *, broken: bool = False) -> None:
        """Start empty."""
        self.broken = broken
        self.sightings: list[tuple[str, int, Sighting]] = []
        self.signals: list[tuple[str, ProcessKey, str, SignalResult]] = []
        self.refusals: list[tuple[str, Refusal]] = []

    def looked(self, marker: str, round_number: int, sightings: Sequence[Sighting]) -> None:
        """Keep the sightings of one round."""
        self._check()
        self.sightings.extend((marker, round_number, item) for item in sightings)

    def signalled(self, marker: str, key: ProcessKey, signal: str, result: SignalResult) -> None:
        """Keep one signal."""
        self._check()
        self.signals.append((marker, key, signal, result))

    def refused(self, marker: str, refusal: Refusal) -> None:
        """Keep one refusal."""
        self._check()
        self.refusals.append((marker, refusal))

    def _check(self) -> None:
        """Fail like a log that cannot be written."""
        if self.broken:
            message = "the log is full"
            raise DecisionLogError(message)
