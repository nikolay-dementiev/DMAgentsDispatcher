"""What a tool call comes to: the result for the caller, and the reply it makes."""

from dataclasses import dataclass

from agents_dispatcher.application.reply import (
    CommonError,
    Failure,
    Notice,
    Payload,
    ReplyError,
    Result,
)
from agents_dispatcher.application.reply_rules import is_failure, reply_to


@dataclass(frozen=True)
class ToolOutcome:
    """The result of one tool call, with the operation it was and its warnings."""

    result: Result[Payload]
    operation: str | None = None
    warnings: tuple[Notice, ...] = ()

    @property
    def payload(self) -> dict[str, object]:
        """Return the reply the caller is given, the same one the command line prints."""
        return reply_to(self.operation, self.result, self.warnings).as_dict()

    @property
    def is_error(self) -> bool:
        """Say whether the call did not do what was asked."""
        return is_failure(self.result)


def failed(error: ReplyError, operation: str | None = None) -> ToolOutcome:
    """Return the outcome of a failure."""
    return ToolOutcome(Failure(error), operation)


def error_outcome(code: str, message: str, operation: str | None = None) -> ToolOutcome:
    """Return the outcome of a failure that has only a code and a message."""
    return failed(CommonError(code, message), operation)
