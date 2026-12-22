"""Read what a command or a tool answered: the successful object, or the error.

Tests that care about the values of an answer read it here. Tests of the shape of a reply read
the raw text themselves.
"""

import json
from collections.abc import Mapping
from typing import Any


def success_of(document: Mapping[str, Any]) -> dict[str, Any]:
    """Return the object of a reply whose call worked; fail on a failure."""
    result = document["result"]
    if list(result) != ["success"]:
        message = f"the answer is not a success: {document!r}"
        raise AssertionError(message)
    return dict(result["success"])


def error_of(document: Mapping[str, Any]) -> dict[str, Any]:
    """Return the error of a reply whose call failed."""
    result = document["result"]
    if list(result) != ["error"]:
        message = f"the answer is not a failure: {document!r}"
        raise AssertionError(message)
    return dict(result["error"])


def reply_success(text: str) -> dict[str, Any]:
    """Return the successful object of a command's standard output."""
    return success_of(json.loads(text))


def reply_error(text: str) -> dict[str, Any]:
    """Return the error of a command's standard output."""
    return error_of(json.loads(text))


def success_reply(operation: str, payload: Mapping[str, object], *, ok: bool = True) -> str:
    """Return the exact standard output of a call of `operation` that answered `payload`."""
    document = {
        "schema_version": 1,
        "operation": operation,
        "ok": ok,
        "result": {"success": dict(payload)},
        "warnings": [],
        "attention": None,
    }
    return json.dumps(document, indent=2) + "\n"
