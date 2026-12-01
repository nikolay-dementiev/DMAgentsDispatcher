"""What a failing command prints: the failure object on stdout, a line for a person on stderr."""

from typing import TextIO

from agents_dispatcher.application.failures import Failure
from agents_dispatcher.domain.run import RunId
from agents_dispatcher.interfaces.cli.exit_codes import EXIT_BY_KIND
from agents_dispatcher.interfaces.cli.output import Output


def failure_object(failure: Failure) -> dict[str, object]:
    """Return the object MCP also returns for the failure: its code and its message."""
    return {"error": {"code": failure.code, "message": failure.text}}


def write_failure(
    stdout: Output,
    stderr: TextIO,
    failure: Failure,
    stderr_text: str,
    *,
    run_id: RunId | None = None,
) -> int:
    """Print the failure object, then the line for a person, and return the exit code.

    The object is the only document on stdout, so nothing is added once an answer is out or was
    being written. The line for a person is written even when stdout fails; the stream's error is
    then raised, and the command ends as a failed write. Otherwise the exit code comes from the
    failure's kind, so the code a caller reads and the code the process returns cannot name
    different failures. `run_id` is given when the failed command had already created that run:
    it goes beside the error, so the caller can follow the run without reading it out of the
    message.
    """
    beside = {} if run_id is None else {"run_id": run_id.value}
    try:
        if not stdout.answered:
            stdout.emit(failure_object(failure) | beside)
    finally:
        stderr.write(stderr_text)
    return EXIT_BY_KIND[failure.kind]
