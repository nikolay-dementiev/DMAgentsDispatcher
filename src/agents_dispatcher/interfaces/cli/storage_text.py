"""The answers of `storage` and `gc` for a person, rendered from the same object a program reads."""

from collections.abc import Mapping

from agents_dispatcher.domain.views import escape_controls

LOG_KIND = "log"
_STEP = 1024
_WHOLE_FROM = 10
_DATE_CHARS = 10
_WHY = {
    "forever": "kept for ever (retention.rescue_s)",
    "only_copy": "kept while the run folder is the only copy of the work",
    "quarantined": "until the quarantine is resolved",
    "not_ended": "until the run ends",
    "no_end_time": "no end time is recorded",
    "end_in_future": "its time lies in the future",
    "absence_unverified": "its processes are not yet shown gone",
    "no_age": "the account was not yet seen after it",
    "unknown": "not made by a run; never removed",
    "in_use": "a process still holds the run",
}
_SUPERVISOR = (
    "A run whose supervisor is gone is closed at the next start; until then all of it stays."
)


def is_storage(payload: Mapping[str, object]) -> bool:
    """Whether the object is the answer of `storage` or `gc`."""
    return {"items", "totals", "failed"} <= set(payload)


def storage_text(payload: Mapping[str, object]) -> str:
    """Return the report: what `gc` would do, or what `storage` holds."""
    items = _dicts(payload.get("items"))
    lines = _gc_lines(items, payload) if "applied" in payload else _storage_lines(items, payload)
    if any(item.get("because") == "not_ended" and item.get("run_id") for item in items):
        lines.append(_SUPERVISOR)
    failed = _dicts(payload.get("failed"))
    if failed:
        lines.append("COULD NOT READ")
        lines += [f"  {entry.get('path')}: {entry.get('error')}" for entry in failed]
    return "".join(escape_controls(line) + "\n" for line in lines)


def _gc_lines(items: list[dict[str, object]], payload: Mapping[str, object]) -> list[str]:
    applied = payload.get("applied") is True
    lines: list[str] = []
    for action, heading in _sections(applied=applied):
        of_action = [item for item in items if item.get("action") == action]
        if of_action:
            lines.append(heading)
            lines += [_line(item) for item in of_action]
    if not lines:
        lines.append("Nothing to remove.")
    staying = [item for item in items if item.get("action") == "keep"]
    if staying:
        lines.append("STAYS")
        lines += _lines(staying)
    totals = payload.get("totals")
    if isinstance(totals, dict):
        freed = totals.get("removed_bytes" if applied else "removable_bytes")
        if freed:
            lines.append(f"{'Freed' if applied else 'Would free'} {_size(freed)}.")
    return lines


def _sections(*, applied: bool) -> list[tuple[str, str]]:
    """Return the parts above STAYS, each with the action it holds."""
    due = ("due", "OLD ENOUGH, NOT REMOVED BY THIS VERSION")
    if applied:
        return [("removed", "REMOVED"), ("failed", "FAILED"), due]
    return [("remove", "WOULD REMOVE (nothing was changed; add --apply)"), due]


def _storage_lines(items: list[dict[str, object]], payload: Mapping[str, object]) -> list[str]:
    totals = payload.get("totals")
    totals = totals if isinstance(totals, dict) else {}
    head = (
        f"Runs: {totals.get('runs')}   Store: {_size(totals.get('store_bytes'))}   "
        f"Logs: {_size(totals.get('log_bytes'))}   "
        f"Run folders: {_size(totals.get('folder_bytes'))}"
    )
    lines = [head]
    if not items:
        lines.append("Nothing is kept that will be removed.")
    for kind in dict.fromkeys(str(item.get("kind")) for item in items):
        of_kind = [item for item in items if item.get("kind") == kind]
        lines.append(f"{kind}: {_size(sum(_bytes(item) for item in of_kind))}")
        lines += _lines(of_kind)
    return lines


def _lines(items: list[dict[str, object]]) -> list[str]:
    """Return one line per item; log files that stay are counted in one line."""
    logs = [i for i in items if i.get("kind") == LOG_KIND and i.get("action") == "keep"]
    lines = [_line(item) for item in items if item not in logs]
    for because in dict.fromkeys(str(item.get("because")) for item in logs):
        same = [item for item in logs if str(item.get("because")) == because]
        total = _size(sum(_bytes(item) for item in same))
        why = "not old enough yet" if because == "not_yet" else _WHY.get(because, because)
        lines.append(f"  log files ({len(same)})  {total}  {why}")
    return lines


def _line(item: Mapping[str, object]) -> str:
    """Return what the item is, its size, why it goes or stays, and where it is."""
    run_id = item.get("run_id")
    label = "ONLY COPY" if item.get("only_copy") else str(item.get("kind"))
    if label == "leftovers":
        label = "worktree record and lock"
    who = f"run {run_id}  {label}" if run_id else label
    line = f"  {who}  {_size(item.get('bytes'))}  {_why(item)}"
    path = item.get("path")
    failed = item.get("action") == "failed" and str(path) not in line
    shown = path and (not run_id or item.get("only_copy") or failed)
    return f"{line}: {path}" if shown else line


def _why(item: Mapping[str, object]) -> str:
    if item.get("action") == "failed":
        return str(item.get("error"))
    because = str(item.get("because"))
    if because == "expired":
        ended = item.get("ended_at")
        return f"ended {str(ended)[:_DATE_CHARS]}" if ended else "old enough"
    if because == "not_yet":
        at = item.get("removes_at")
        return f"not before {str(at)[:_DATE_CHARS]}" if at else "not old enough yet"
    return _WHY.get(because, because)


def _size(value: object) -> str:
    """Return a byte count in the largest unit that keeps it at least 1."""
    amount = float(value) if isinstance(value, int) else 0.0
    unit = "B"
    for larger in ("KB", "MB", "GB", "TB"):
        if amount < _STEP:
            break
        amount, unit = amount / _STEP, larger
    if unit == "B" or amount >= _WHOLE_FROM:
        return f"{amount:.0f} {unit}"
    return f"{amount:.1f} {unit}"


def _bytes(item: Mapping[str, object]) -> int:
    value = item.get("bytes")
    return value if isinstance(value, int) else 0


def _dicts(value: object) -> list[dict[str, object]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []
