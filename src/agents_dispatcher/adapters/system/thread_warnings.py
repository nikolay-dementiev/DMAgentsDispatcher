"""Keep the warnings of a call per thread: tool calls run side by side, one thread each."""

import threading

from agents_dispatcher.application.reply import Notice, bounded_notices


class ThreadWarnings:
    """A warning reaches the call of the thread that raised it, and no other.

    A warning outside a call, as of the server's own start or a background thread, is not kept;
    its writer still prints it on standard error.
    """

    def __init__(self) -> None:
        """Start with no call in any thread."""
        self._local = threading.local()

    def begin(self) -> None:
        """Start the call of this thread."""
        self._local.kept = []

    def add(self, code: str, message: str) -> None:
        """Keep one warning of this thread's call."""
        kept: list[Notice] | None = getattr(self._local, "kept", None)
        if kept is not None:
            kept.append(Notice(code, message))

    def taken(self) -> tuple[Notice, ...]:
        """Return the warnings of this thread's call."""
        kept: list[Notice] = getattr(self._local, "kept", [])
        return bounded_notices(kept, "; standard error has them all")
