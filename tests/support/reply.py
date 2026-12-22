"""Read what a command or a tool answered: the successful object, or the error.

Tests that care about the values of an answer read it here. Tests of the shape of a reply read
the raw text themselves.
"""

import json
from collections.abc import Mapping
from typing import Any


def success_of(document: Mapping[str, Any]) -> dict[str, Any]:
    """Return the object of an answer that is not a failure; fail on a failure."""
    if "error" in document:
        message = f"the answer is a failure: {document!r}"
        raise AssertionError(message)
    return dict(document)


def error_of(document: Mapping[str, Any]) -> dict[str, Any]:
    """Return the error of a failure, with the members that go with it (a run, a rejection)."""
    if "error" not in document:
        message = f"the answer is not a failure: {document!r}"
        raise AssertionError(message)
    beside = {key: value for key, value in document.items() if key != "error"}
    return {**document["error"], **beside}


def reply_success(text: str) -> dict[str, Any]:
    """Return the successful object of a command's standard output."""
    return success_of(json.loads(text))


def reply_error(text: str) -> dict[str, Any]:
    """Return the error of a command's standard output."""
    return error_of(json.loads(text))
