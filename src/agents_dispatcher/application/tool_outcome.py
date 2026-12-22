"""What a tool call comes to: the result for the caller, and the reply it makes."""

from dataclasses import dataclass

from agents_dispatcher.application.reply import (
    Answer,
    AttentionItem,
    CommonError,
    Failure,
    Notice,
    ReplyError,
    Result,
    reply_to,
)


@dataclass(frozen=True)
class ToolOutcome:
    """The result of one tool call, with the operation it was and its warnings."""

    result: Result[Answer]
    operation: str | None = None
    warnings: tuple[Notice, ...] = ()
    attention: tuple[AttentionItem, ...] | None = None

    @property
    def payload(self) -> dict[str, object]:
        """Return the reply the caller is given, the same one the command line prints."""
        reply = reply_to(self.operation, self.result, self.warnings, self.attention)
        return reply.as_dict()

    @property
    def is_error(self) -> bool:
        """Say whether the call did not do what was asked."""
        return isinstance(self.result, Failure)


def failed(error: ReplyError, operation: str | None = None) -> ToolOutcome:
    """Return the outcome of a failure."""
    return ToolOutcome(Failure(error), operation)


def error_outcome(code: str, message: str, operation: str | None = None) -> ToolOutcome:
    """Return the outcome of a failure that has only a code and a message."""
    return failed(CommonError(code, message), operation)
