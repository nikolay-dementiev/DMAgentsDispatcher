"""Turns the output of a worker, as it grows, into tool-call records of its run."""

from agents_dispatcher.application.errors import WorkLogError
from agents_dispatcher.application.ports import ToolCallLog, ToolStream
from agents_dispatcher.domain.run import RunId


class ToolCallFeed:
    """The sink the confinement hands each new piece of output to."""

    def __init__(self, stream: ToolStream, log: ToolCallLog, run_id: RunId) -> None:
        """Keep the reader, the log and the run the calls belong to."""
        self._stream = stream
        self._log = log
        self._run_id = run_id

    def __call__(self, chunk: str) -> None:
        """Log each call the chunk completed; raise the first write failure after all were tried."""
        first: WorkLogError | None = None
        for call in self._stream.feed(chunk):
            try:
                self._log.record(self._run_id, call)
            except WorkLogError as error:
                first = first or error
        if first is not None:
            raise first
