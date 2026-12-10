"""Decoding one line of the work log: a record, a record of another version, or damage."""

import json
from enum import Enum

from agents_dispatcher.application.log_read import DecodedRecord, instant_of
from agents_dispatcher.application.schema_check import check
from agents_dispatcher.application.tool_schemas import LOG_RECORD_SCHEMA

_MAX_DEPTH = 64  # nesting a record may have; the writer's own records are a few levels deep
_DEPTH_LOOK = 32  # a line with fewer brackets than this cannot be deeper than the bound
KNOWN_VERSION = 1  # the members of record version 1 are the only ones this reader understands


class LineVerdict(Enum):
    """Why a line is not shown."""

    DAMAGED = "damaged"
    UNKNOWN_VERSION = "unknown_version"


def _refuse_constant(name: str) -> float:
    """Refuse NaN and Infinity: JSON has no such numbers and the answer could not carry them."""
    message = f"{name} is not a JSON number"
    raise ValueError(message)


def _finite_float(text: str) -> float:
    """Read a fraction or exponent number; one too large for a float is refused."""
    number = float(text)
    if number in (float("inf"), float("-inf")):
        message = f"{text} is beyond a float"
        raise ValueError(message)
    return number


def _too_deep(value: object) -> bool:
    """Whether `value` nests deeper than the bound; walks without recursion."""
    stack: list[tuple[object, int]] = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        children = (
            item.values() if isinstance(item, dict) else item if isinstance(item, list) else ()
        )
        if depth > _MAX_DEPTH:
            return True
        stack.extend((child, depth + 1) for child in children)
    return False


def decode_line(line: bytes) -> DecodedRecord | LineVerdict:
    """Decode one line: a record, a record of another version, or damage.

    Bytes that are not text, a number too long to read and a nesting too deep to parse each cost
    that one line and nothing else.
    """
    try:
        value = json.loads(
            line.decode("utf-8"), parse_constant=_refuse_constant, parse_float=_finite_float
        )
    except (ValueError, RecursionError):
        return LineVerdict.DAMAGED
    version = value.get("v") if isinstance(value, dict) else None
    if not isinstance(version, int) or isinstance(version, bool):
        return LineVerdict.DAMAGED
    if version != KNOWN_VERSION:
        return LineVerdict.UNKNOWN_VERSION
    stamp = value.get("time_utc")
    instant = instant_of(stamp) if isinstance(stamp, str) else None
    if instant is None:
        return LineVerdict.DAMAGED
    brackets = line.count(b"[") + line.count(b"{")
    too_deep = brackets > _DEPTH_LOOK and _too_deep(value)  # loads, but cannot be written back
    if too_deep or check(LOG_RECORD_SCHEMA, value) is not None:
        return LineVerdict.DAMAGED  # a line the answer's own schema would refuse is not shown
    author = value.get("author")
    component = author.get("component") if isinstance(author, dict) else None
    return DecodedRecord(instant, component if isinstance(component, str) else None, value)
