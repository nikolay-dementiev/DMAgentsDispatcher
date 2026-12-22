"""Read the failure object a failing command prints on standard output."""

import json
from collections.abc import Mapping

from agents_dispatcher.interfaces.cli.failure_codes import ALL_CODES


def failure_of(stdout: str) -> dict[str, str]:
    """Return the error of a stdout that is exactly one failure object.

    Fails when stdout holds anything else, when the object is not printed the way every command
    object is, or when its code is not in the table of codes.
    """
    document = json.loads(stdout)
    if stdout != json.dumps(document, indent=2) + "\n":
        message = f"stdout is not one indented JSON document: {stdout!r}"
        raise AssertionError(message)
    result = document.get("result", {})
    if list(result) != ["error"] or sorted(result["error"]) != ["code", "message"]:
        message = f"stdout is not a failure object: {document!r}"
        raise AssertionError(message)
    error: dict[str, str] = result["error"]
    if error["code"] not in ALL_CODES:
        message = f"the code {error['code']!r} is not in the table of failure codes"
        raise AssertionError(message)
    return error


def failure_reply(operation: str | None, error: Mapping[str, object]) -> str:
    """Return the exact standard output of a failed call of `operation`."""
    document: dict[str, object] = {
        "schema_version": 1,
        "operation": operation,
        "ok": False,
        "result": {"error": dict(error)},
        "warnings": [],
        "attention": None,
    }
    return json.dumps(document, indent=2) + "\n"
