"""What a tool call comes to: the result for the caller."""

from dataclasses import dataclass

from agents_dispatcher.application.reply import (
    CommonError,
    Failure,
    Payload,
    ReplyError,
    ResultWith,
    unframed,
)


@dataclass(frozen=True)
class ToolOutcome:
    """The result of one tool call.

    A failure is a call that did not do what was asked: invalid arguments, an unknown run, a
    rejected submission, a failure of the SDK. `payload` is the public object, the same one the
    command line prints.
    """

    result: ResultWith[Payload, ReplyError]

    @property
    def payload(self) -> dict[str, object]:
        """Return the object the caller is given."""
        return unframed(self.result)

    @property
    def is_error(self) -> bool:
        """Say whether the call did not do what was asked."""
        return isinstance(self.result, Failure)


def failed(error: ReplyError) -> ToolOutcome:
    """Return the outcome of a failure."""
    return ToolOutcome(Failure(error))


def error_outcome(code: str, message: str) -> ToolOutcome:
    """Return the outcome of a failure that has only a code and a message."""
    return failed(CommonError(code, message))
