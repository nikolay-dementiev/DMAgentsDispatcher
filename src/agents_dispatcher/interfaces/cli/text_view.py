"""The text form of a command's object: for a person, not a parsing contract.

The renderer is pure. It shows every member of the object in the object's own order under one
headline chosen from the members present, and it escapes every string so that text that came
from a run cannot move the cursor. Only the one-line summary of a log record is cut, and it ends
in "..." when it is.
"""

import json
from collections.abc import Mapping
from datetime import datetime

from agents_dispatcher.domain.views import escape_controls
from agents_dispatcher.interfaces.cli.storage_text import is_storage, storage_text

_BLOCK_OVER = 80
_STEP = "  "


def render_text(payload: Mapping[str, object]) -> str:
    """Return the object as lines: a headline, then `key: value` for every member."""
    if _is_log(payload):
        return _log_text(payload)
    if is_storage(payload):
        return storage_text(payload)
    lines: list[str] = []
    headline = _headline(payload)
    if headline:
        lines.append(escape_controls(headline))
    members = dict(payload)
    error = members.get("error")
    if isinstance(error, dict):
        del members["error"]
        members = {**error, **members}
    for key, value in members.items():
        lines.extend(_member(key, value, 0))
    return "\n".join(lines) + "\n"


_LOG_SUMMARY_CHARS = 160


def _is_log(payload: Mapping[str, object]) -> bool:
    """Whether the object is the answer of `log`."""
    return {"records", "damaged", "unknown_version", "bytes_bound_hit"} <= set(payload)


def _log_text(payload: Mapping[str, object]) -> str:
    """Return the answer of `log` for a person: one record per line, then what was left out."""
    records = payload.get("records")
    lines = [_log_line(item) for item in _items(records) if isinstance(item, dict)]
    lines.append(f"-- {payload.get('count')} records ({payload.get('source')} log)")
    if payload.get("truncated"):
        cause = (
            "the byte bound public.log_answer_bytes"
            if payload.get("bytes_bound_hit")
            else f"the limit of {payload.get('limit')}"
        )
        lines.append(f"-- older matching records exist and were left out by {cause}")
    labels = (("damaged", "damaged lines"), ("unknown_version", "records of an unknown version"))
    for key, label in labels:
        problems = payload.get(key)
        if isinstance(problems, dict) and problems.get("count"):
            where = ", ".join(str(place) for place in _items(problems.get("where")))
            lines.append(f"-- {problems['count']} {label}: {where}")
    lines.extend(f"-- note: {note}" for note in _items(payload.get("notes")))
    return "\n".join(escape_controls(line) for line in lines) + "\n"


def _items(value: object) -> list[object]:
    """Return a list member as a list, and anything else as nothing."""
    return value if isinstance(value, list) else []


def _log_line(record: dict[str, object]) -> str:
    """Return one record as a line: local time with offset, level, component, action, summary."""
    author = record.get("author")
    component = author.get("component") if isinstance(author, dict) else None
    when = _local_time(record.get("time_local"))
    head = f"{when} {record.get('level')} {component} {record.get('action')}"
    summary = _summary(record)
    return f"{head} {summary}" if summary else head


def _local_time(value: object) -> str:
    """Return the local time to whole seconds with its offset, so `--since` accepts it."""
    try:
        return datetime.fromisoformat(str(value)).isoformat(timespec="seconds")
    except ValueError:
        return str(value)


def _summary(record: dict[str, object]) -> str:
    """Return a short account of what ran and how it ended."""
    result = record.get("result")
    if isinstance(result, dict):
        code, signal = result.get("exit_code"), result.get("signal")
        if code is not None:
            how = f"exit {code}"
        else:
            how = f"signal {signal}" if signal is not None else "end unknown"
        text = f"{how} {result.get('excerpt') or ''}".strip()
    else:
        data = record.get("data")
        text = json.dumps(data, separators=(",", ":"), ensure_ascii=False) if data else ""
    if len(text) <= _LOG_SUMMARY_CHARS:
        return text
    return text[: _LOG_SUMMARY_CHARS - 3] + "..."


def _headline(payload: Mapping[str, object]) -> str:
    """Choose the headline from the members present, as the tool schemas' alternatives do."""
    for rule in _RULES:
        text = rule(payload)
        if text is not None:
            return text
    return ""


def _error_rule(payload: Mapping[str, object]) -> str | None:
    error = payload.get("error")
    return f"error {error.get('code')}" if isinstance(error, dict) else None


def _status_rule(payload: Mapping[str, object]) -> str | None:
    run = payload.get("run")
    if "target" in payload and isinstance(run, dict):
        return f"run {run.get('run_id')} is {run.get('state')}"
    return None


def _started_rule(payload: Mapping[str, object]) -> str | None:
    if set(payload) == {"run_id", "state"}:
        return f"run {payload['run_id']} is {payload['state']}"
    return None


def _list_rule(payload: Mapping[str, object]) -> str | None:
    runs = payload.get("runs")
    if "truncated" not in payload or not isinstance(runs, list):
        return None
    more = (
        f"; more runs exist beyond the limit of {payload['limit']}" if payload["truncated"] else ""
    )
    return f"{len(runs)} runs (newest first){more}"


def _result_rule(payload: Mapping[str, object]) -> str | None:
    if "completion" in payload and "status" in payload:
        return f"completion {payload['completion']}"
    return None


def _stop_rule(payload: Mapping[str, object]) -> str | None:
    if "disposition" in payload:
        return f"stop of run {payload.get('run_id')}: {payload['disposition']}"
    return None


def _report_rule(payload: Mapping[str, object]) -> str | None:
    if "terminal_reason" in payload:
        return f"run {payload.get('run_id')} ended {payload['terminal_reason']}"
    return None


def _quarantine_rule(payload: Mapping[str, object]) -> str | None:
    if "outcome" in payload and "survivors" in payload:
        return f"run {payload.get('run_id')} outcome {payload['outcome']}"
    return None


def _recommendation_rule(payload: Mapping[str, object]) -> str | None:
    if payload.get("decision") == "RECOMMENDATION":
        return f"recommendation: model {payload.get('model')}, effort {payload.get('effort')}"
    return None


_RULES = (
    _error_rule,
    _status_rule,
    _started_rule,
    _list_rule,
    _result_rule,
    _stop_rule,
    _report_rule,
    _quarantine_rule,
    _recommendation_rule,
)


def _member(key: str, value: object, depth: int) -> list[str]:
    """Return the lines of one member, indented by `depth` steps."""
    pad = _STEP * depth
    key = escape_controls(str(key))
    if isinstance(value, dict):
        if not value:
            return [f"{pad}{key}: (none)"]
        lines = [f"{pad}{key}:"]
        for name, item in value.items():
            lines.extend(_member(name, item, depth + 1))
        return lines
    if isinstance(value, list):
        return _list(key, value, depth)
    return _scalar(key, value, depth)


def _list(key: str, value: list[object], depth: int) -> list[str]:
    """Return a list: scalars on one line, objects as `- ` blocks, empty as `(none)`."""
    pad = _STEP * depth
    if not value:
        return [f"{pad}{key}: (none)"]
    if all(not isinstance(item, dict | list) for item in value):
        return [f"{pad}{key}: " + ", ".join(escape_controls(_plain(item)) for item in value)]
    lines = [f"{pad}{key}:"]
    for item in value:
        lines.extend(_item(item, depth + 1))
    return lines


def _item(item: object, depth: int) -> list[str]:
    """Return one list item as a block whose first line starts with `- `."""
    pad = _STEP * depth
    if isinstance(item, dict):
        inner: list[str] = []
        for name, member in item.items():
            inner.extend(_member(name, member, depth + 1))
        if not inner:
            return [f"{pad}- (none)"]
        first = inner[0][len(pad) + len(_STEP) :]
        return [f"{pad}- {first}", *inner[1:]]
    if isinstance(item, list):
        return [f"{pad}- " + ", ".join(escape_controls(_plain(part)) for part in item)]
    return [f"{pad}- {escape_controls(_plain(item))}"]


def _scalar(key: str, value: object, depth: int) -> list[str]:
    """Return a scalar: one line, or a block when the text is long or has several lines."""
    pad = _STEP * depth
    text = _plain(value)
    if isinstance(value, str) and ("\n" in text or "\r" in text or len(text) > _BLOCK_OVER):
        lines = [f"{pad}{key}:"]
        lines.extend(f"{pad}{_STEP}{escape_controls(line)}" for line in text.splitlines() or [""])
        return lines
    return [f"{pad}{key}: {escape_controls(text)}"]


def _plain(value: object) -> str:
    """Return a scalar as text: `-` for nothing, `true` and `false` for booleans."""
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "true" if value else "false"
    if value == "":
        return "(empty)"
    return str(value)
