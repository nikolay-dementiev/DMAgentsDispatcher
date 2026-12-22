"""The reply a front end sends: one shape for every operation.

The result is a tagged union: the answer of the operation, or an error. A caller reads which case
arrived. `ok` says something else: whether everything went well.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol, assert_never

SCHEMA_VERSION = 1

Payload = Mapping[str, object]


class ReplyError(Protocol):
    """What every error of a reply has; a new kind of error is a new type behind this."""

    @property
    def code(self) -> str:
        """The stable code a caller can decide on."""
        ...

    @property
    def message(self) -> str:
        """The text for a person."""
        ...

    def as_dict(self) -> dict[str, object]:
        """Return the error as plain values."""
        ...


@dataclass(frozen=True)
class CommonError:
    """An error with a code and a message, the usual case."""

    code: str
    message: str

    def as_dict(self) -> dict[str, object]:
        """Return the two members every error has."""
        return {"code": self.code, "message": self.message}


@dataclass(frozen=True)
class RunError:
    """An error that leaves a run behind, and names it."""

    code: str
    message: str
    run_id: str

    def as_dict(self) -> dict[str, object]:
        """Return the error with the run."""
        return {"code": self.code, "message": self.message, "run_id": self.run_id}


@dataclass(frozen=True)
class RejectedError:
    """A submission no provider could take, with every link that was evaluated."""

    code: str
    message: str
    rejection: Payload

    def as_dict(self) -> dict[str, object]:
        """Return the error with the rejection."""
        return {"code": self.code, "message": self.message, "rejection": dict(self.rejection)}


@dataclass(frozen=True)
class Success[T]:
    """The case of a call that worked: what the operation answers."""

    payload: T


@dataclass(frozen=True)
class Failure[E: ReplyError]:
    """The case of a call that did not do what was asked."""

    error: E


# Two names because Python 3.12 has no default for a type parameter; with 3.13 as the oldest
# version both become one `Result[T, E = CommonError]`.
type ResultWith[T, E: ReplyError] = Success[T] | Failure[E]
type Result[T] = ResultWith[T, CommonError]


@dataclass(frozen=True)
class Notice:
    """A warning: something a caller should know about this call."""

    code: str
    message: str


@dataclass(frozen=True)
class AttentionItem:
    """A state that waits for the user, with the next step."""

    id: str
    code: str
    message: str
    remedy: str


def error_values(error: ReplyError) -> dict[str, object]:
    """Return an error as plain values; `code` and `message` are there whatever its type says."""
    fixed: dict[str, object] = {"code": error.code, "message": error.message}
    return fixed | {key: value for key, value in error.as_dict().items() if key not in fixed}


def unframed(result: ResultWith[Payload, ReplyError]) -> dict[str, object]:
    """Return the object a front end prints without the envelope."""
    match result:
        case Success(payload):
            return dict(payload)
        case Failure(error):
            values = error_values(error)
            body = {"code": values.pop("code"), "message": values.pop("message")}
            return {"error": body} | values
        case _ as never:
            assert_never(never)


@dataclass(frozen=True)
class Reply:
    """The six members of every reply. `attention` is None when nothing was looked at."""

    operation: str | None
    ok: bool
    result: ResultWith[Payload, ReplyError]
    warnings: tuple[Notice, ...] = ()
    attention: tuple[AttentionItem, ...] | None = None

    def __post_init__(self) -> None:
        """Refuse a failed call that claims all went well."""
        if self.ok and isinstance(self.result, Failure):
            message = "a failed call cannot be ok"
            raise ValueError(message)

    def as_dict(self) -> dict[str, object]:
        """Return the reply as plain values, in contract order."""
        match self.result:
            case Success(payload):
                result: dict[str, object] = {"success": dict(payload)}
            case Failure(error):
                result = {"error": error_values(error)}
            case _ as never:
                assert_never(never)
        attention = None
        if self.attention is not None:
            attention = [
                {
                    "id": item.id,
                    "code": item.code,
                    "message": item.message,
                    "remedy": item.remedy,
                }
                for item in self.attention
            ]
        return {
            "schema_version": SCHEMA_VERSION,
            "operation": self.operation,
            "ok": self.ok,
            "result": result,
            "warnings": [{"code": n.code, "message": n.message} for n in self.warnings],
            "attention": attention,
        }
