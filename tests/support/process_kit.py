"""Starters for tests: a real one that writes no log, and a spy that starts nothing."""

import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field

from agents_dispatcher.adapters.system.subprocess_starter import SubprocessStarter
from agents_dispatcher.application.errors import ProcessStartError
from agents_dispatcher.application.ports import ProcessResult, ProcessSpec, StartedProcess


class NullLedger:
    """A ledger that records nothing, for tests whose subject is not the log."""

    def starting(self, spec: ProcessSpec, process_id: str, env_names: Sequence[str]) -> None:
        """Ignore the start record."""

    def started(
        self, spec: ProcessSpec, process_id: str, pid: int, start_time_s: float | None
    ) -> None:
        """Ignore the identity of the child."""

    def ended(  # noqa: PLR0913 - mirrors the port signature
        self,
        spec: ProcessSpec,
        process_id: str,
        *,
        returncode: int | None,
        signal: int | None,
        duration_s: float,
        output: bytes,
    ) -> None:
        """Ignore the end record."""


def plain_starter() -> SubprocessStarter:
    """Return a real starter that writes no work log."""
    return SubprocessStarter(
        NullLedger(),
        new_process_id=lambda: str(uuid.uuid4()),
        start_time_of=lambda _pid: None,
        monotonic=time.monotonic,
    )


@dataclass
class SpyStarter:
    """A starter that starts nothing: it keeps each spec and answers the canned result."""

    result: ProcessResult = field(default_factory=lambda: ProcessResult(0, b"", b""))
    failure: ProcessStartError | None = None
    specs: list[ProcessSpec] = field(default_factory=list)

    def run(self, spec: ProcessSpec) -> ProcessResult:
        """Keep the spec; fail or answer as configured."""
        self.specs.append(spec)
        if self.failure is not None:
            raise self.failure
        return self.result

    def start_detached(self, spec: ProcessSpec) -> StartedProcess:
        """Keep the spec; fail as configured or hand back a child that takes any input."""
        self.specs.append(spec)
        if self.failure is not None:
            raise self.failure
        return _SpyChild()


class _SpyChild:
    """A detached child that exists only on paper."""

    pid = 1

    def hand_over(self, data: bytes, timeout_s: float) -> None:
        """Accept the input."""
