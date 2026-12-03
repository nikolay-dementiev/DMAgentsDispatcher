"""Follows a file a worker is writing and hands each new piece of text to a sink, once.

A look reads at most `chunk_bytes`, so a flood of output cannot make one scan of the watch long;
the final drain reads what is left. A character cut between two reads is held until it is whole.
"""

import codecs
from collections.abc import Callable
from pathlib import Path


class OutputTail:
    """Reads the growth of one file from where the last look stopped."""

    def __init__(self, path: Path, sink: Callable[[str], None] | None, *, chunk_bytes: int) -> None:
        """Keep the file, the sink (None reads nothing) and the bound of one look."""
        self._path = path
        self._sink = sink
        self._chunk_bytes = chunk_bytes
        self._offset = 0
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    def pump(self) -> None:
        """Deliver at most one bound of new text; a file not created yet gives nothing."""
        self._deliver(self._chunk_bytes)

    def drain(self) -> None:
        """Deliver all the text that is left, even a character the file ends in the middle of."""
        while self._deliver(self._chunk_bytes):
            pass
        if self._sink is not None:
            text = self._decoder.decode(b"", final=True)
            if text:
                self._sink(text)

    def _deliver(self, limit: int) -> bool:
        """Read up to `limit` new bytes and give them to the sink; return whether any came."""
        if self._sink is None:
            return False
        try:
            with self._path.open("rb") as handle:
                handle.seek(self._offset)
                data = handle.read(limit)
        except FileNotFoundError:
            return False  # the worker has not written yet
        if not data:
            return False
        self._offset += len(data)
        text = self._decoder.decode(data)
        if text:
            self._sink(text)
        return True
