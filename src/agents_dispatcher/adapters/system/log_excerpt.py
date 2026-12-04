"""The excerpt of an output for the work log: redacted first, then bounded in bytes.

Redaction runs before the cut, so a cut can never leave the front of a secret in clear. The size
and the hash are those of the whole output, not of the excerpt.
"""

import hashlib
import re
from collections.abc import Sequence
from pathlib import Path

from agents_dispatcher.adapters.system.log_record import RecordResult
from agents_dispatcher.application.ports import DIGEST_HEAD_BYTES, OutputDigest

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


def digest_of(data: bytes) -> OutputDigest:
    """Describe an output that is already in memory."""
    return OutputDigest(len(data), hashlib.sha256(data).hexdigest(), data[:DIGEST_HEAD_BYTES])


def digest_file(path: Path, chunk_bytes: int) -> OutputDigest:
    """Describe a file by reading it in chunks, so its size does not decide the memory used.

    The size and the hash are those of the whole file. Raises `OSError` when it cannot be read.
    """
    hasher = hashlib.sha256()
    size = 0
    head = b""
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_bytes):
            hasher.update(chunk)
            size += len(chunk)
            if len(head) < DIGEST_HEAD_BYTES:
                head += chunk[: DIGEST_HEAD_BYTES - len(head)]
    return OutputDigest(size, hasher.hexdigest(), head)


def result_of_output(  # noqa: PLR0913 - the members of a result are what the format names
    *,
    exit_code: int | None,
    signal: int | None,
    duration_s: float | None,
    output: OutputDigest | bytes | None,
    excerpt_bytes: int,
    patterns: Sequence[re.Pattern[str]],
) -> RecordResult:
    """Describe how a process ended: the whole output by size and hash, a part of it in clear.

    An output that could not be read (`None`) claims no size, hash or excerpt.
    """
    if output is None:
        return RecordResult(exit_code, signal, duration_s, None, None, None)
    digest = digest_of(output) if isinstance(output, bytes) else output
    text = digest.head.decode("utf-8", errors="replace")
    return RecordResult(
        exit_code=exit_code,
        signal=signal,
        duration_s=duration_s,
        output_bytes=digest.size,
        output_sha256=digest.sha256,
        excerpt=excerpt_of(text, excerpt_bytes, patterns),
    )
