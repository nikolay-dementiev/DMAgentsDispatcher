"""One work-log record: a single JSON line with the fields the work-log decision names.

A field that does not apply to a record is `null`, never invented. The environment is written as
names only. The caller gives the instant and the display zone, so the record reads no clock.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, tzinfo
from enum import Enum

RECORD_VERSION = 1


class RecordKind(Enum):
    """What a record reports."""

    ACTION = "action"
    PROCESS_START = "process_start"
    PROCESS_END = "process_end"
    TOOL_CALL = "tool_call"
    OBSERVATION = "observation"
    LOG_FAILURE = "log_failure"


class RecordLevel(Enum):
    """How much the record matters."""

    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


@dataclass(frozen=True)
class RecordAuthor:
    """Who wrote the record: the component and the process it ran in."""

    component: str
    process_name: str
    pid: int
    process_start: float | None
    boot_id: str | None
    run_id: str | None
    provider: str | None
    model: str | None
    caller: str | None

    def as_object(self) -> dict[str, object]:
        """Return the members in the order the format fixes."""
        return {
            "component": self.component,
            "process_name": self.process_name,
            "pid": self.pid,
            "process_start": self.process_start,
            "boot_id": self.boot_id,
            "run_id": self.run_id,
            "provider": self.provider,
            "model": self.model,
            "caller": self.caller,
        }


@dataclass(frozen=True)
class RecordExec:
    """What was executed: the argument vector, the working directory, the environment names."""

    argv: tuple[str, ...]
    cwd: str | None
    env_names: tuple[str, ...] = field(default_factory=tuple)

    @classmethod
    def from_environment(
        cls, *, argv: Sequence[str], cwd: str, environment: Mapping[str, str]
    ) -> "RecordExec":
        """Keep the names of `environment`, sorted, and drop every value."""
        return cls(argv=tuple(argv), cwd=cwd, env_names=tuple(sorted(environment)))

    def as_object(self) -> dict[str, object]:
        """Return the members in the order the format fixes."""
        return {"argv": list(self.argv), "cwd": self.cwd, "env_names": list(self.env_names)}


@dataclass(frozen=True)
class RecordResult:
    """How a process ended: exit code or signal, duration, output size and hash, an excerpt."""

    exit_code: int | None
    signal: int | None
    duration_s: float | None
    output_bytes: int | None
    output_sha256: str | None
    excerpt: str | None

    def as_object(self) -> dict[str, object]:
        """Return the members in the order the format fixes."""
        return {
            "exit_code": self.exit_code,
            "signal": self.signal,
            "duration_s": self.duration_s,
            "output_bytes": self.output_bytes,
            "output_sha256": self.output_sha256,
            "excerpt": self.excerpt,
        }


def build_record(  # noqa: PLR0913 - the members of a record are what the format names
    *,
    now_s: float,
    zone: tzinfo,
    kind: RecordKind,
    level: RecordLevel,
    author: RecordAuthor,
    action: str,
    exec_part: RecordExec | None = None,
    result: RecordResult | None = None,
    data: Mapping[str, object] | None = None,
) -> str:
    """Return the record as one line of JSON, without the line feed."""
    record: dict[str, object] = {
        "v": RECORD_VERSION,
        "time_utc": _utc(now_s),
        "time_local": datetime.fromtimestamp(now_s, tz=zone).isoformat(timespec="microseconds"),
        "kind": kind.value,
        "level": level.value,
        "author": author.as_object(),
        "action": action,
        "exec": None if exec_part is None else exec_part.as_object(),
        "result": None if result is None else result.as_object(),
        "data": {} if data is None else dict(data),
    }
    return json.dumps(record, separators=(",", ":"), allow_nan=False)


def _utc(now_s: float) -> str:
    """Return the instant in UTC, to the microsecond, marked with `Z`."""
    stamp = datetime.fromtimestamp(now_s, tz=UTC).isoformat(timespec="microseconds")
    return stamp.removesuffix("+00:00") + "Z"
