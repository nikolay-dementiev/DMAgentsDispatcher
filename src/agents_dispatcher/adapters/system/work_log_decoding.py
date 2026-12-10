"""Decoding one line of the work log: a record, a record of another version, or damage."""

import json
from enum import Enum

from agents_dispatcher.application.log_read import DecodedRecord, instant_of

KNOWN_VERSION = 1  # the members of record version 1 are the only ones this reader understands


class LineVerdict(Enum):
    """Why a line is not shown."""

    DAMAGED = "damaged"
    UNKNOWN_VERSION = "unknown_version"


def decode_line(line: bytes) -> DecodedRecord | LineVerdict:
    """Decode one line: a record, a record of another version, or damage.

    Bytes that are not text, a number too long to read and a nesting too deep to parse each cost
    that one line and nothing else.
    """
    try:
        value = json.loads(line.decode("utf-8"))
    except (ValueError, RecursionError):
        return LineVerdict.DAMAGED
    if not isinstance(value, dict):
        return LineVerdict.DAMAGED
    version = value.get("v")
    if not isinstance(version, int) or isinstance(version, bool):
        return LineVerdict.DAMAGED
    if version != KNOWN_VERSION:
        return LineVerdict.UNKNOWN_VERSION
    stamp = value.get("time_utc")
    instant = instant_of(stamp) if isinstance(stamp, str) else None
    if instant is None:
        return LineVerdict.DAMAGED
    author = value.get("author")
    component = author.get("component") if isinstance(author, dict) else None
    return DecodedRecord(instant, component if isinstance(component, str) else None, value)
