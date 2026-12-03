"""The excerpt of an output for the work log: redacted first, then bounded in bytes.

Redaction runs before the cut, so a cut can never leave the front of a secret in clear. The size
and the hash are those of the whole output, not of the excerpt.
"""

import hashlib
import re
from collections.abc import Sequence

from agents_dispatcher.adapters.system.log_record import RecordResult

REDACTED = "[redacted]"


def compile_patterns(patterns: Sequence[str]) -> tuple[re.Pattern[str], ...]:
    """Compile the redaction patterns; a pattern that is not valid is named in the failure."""
    compiled: list[re.Pattern[str]] = []
    for pattern in patterns:
        try:
            compiled.append(re.compile(pattern))
        except re.error as error:
            message = f"redaction pattern {pattern!r} is not a regular expression: {error}"
            raise ValueError(message) from error
    for pattern, expression in zip(patterns, compiled, strict=True):
        if expression.search("") is not None:
            message = (
                f"redaction pattern {pattern!r} matches the empty text and would mark every gap"
            )
            raise ValueError(message)
    return tuple(compiled)


def excerpt_of(text: str, limit_bytes: int, patterns: Sequence[re.Pattern[str]]) -> str:
    """Return `text` with every match of a pattern replaced, cut to at most `limit_bytes` bytes."""
    redacted = text
    for pattern in patterns:
        redacted = pattern.sub(REDACTED, redacted)
    encoded = redacted.encode("utf-8")
    if len(encoded) <= limit_bytes:
        return redacted
    return encoded[:limit_bytes].decode("utf-8", errors="ignore")


def result_of_output(  # noqa: PLR0913 - the members of a result are what the format names
    *,
    exit_code: int | None,
    signal: int | None,
    duration_s: float | None,
    output: bytes,
    excerpt_bytes: int,
    patterns: Sequence[re.Pattern[str]],
) -> RecordResult:
    """Describe how a process ended: the whole output by size and hash, a part of it in clear."""
    text = output.decode("utf-8", errors="replace")
    return RecordResult(
        exit_code=exit_code,
        signal=signal,
        duration_s=duration_s,
        output_bytes=len(output),
        output_sha256=hashlib.sha256(output).hexdigest(),
        excerpt=excerpt_of(text, excerpt_bytes, patterns),
    )
