"""What went wrong beside a call and did not stop it, gathered for that call's reply."""

from collections.abc import Callable
from typing import Protocol

from agents_dispatcher.application.reply import Notice

STORE_LEFTOVER = "STORE_LEFTOVER"
SWEEP_PROBLEM = "SWEEP_PROBLEM"
LOG_LINE_LOST = "LOG_LINE_LOST"


class WarningSink(Protocol):
    """Takes a warning of the call that is running."""

    def add(self, code: str, message: str) -> None:
        """Keep one warning."""
        ...


class CallWarnings(WarningSink, Protocol):
    """The warnings of one call at a time for each caller that runs calls."""

    def begin(self) -> None:
        """Forget what an earlier call left and start to keep."""
        ...

    def taken(self) -> tuple[Notice, ...]:
        """Return what was kept since `begin`, in the order it came."""
        ...


def told_and_kept(
    sink: WarningSink, code: str, write: Callable[[str], None]
) -> Callable[[str], None]:
    """Return a writer that keeps a warning for the reply of the call, then writes it.

    Kept first: standard error that is gone must not also take the warning from the reply.
    """

    def warn(message: str) -> None:
        sink.add(code, message)
        write(message)

    return warn
