"""The payloads a front end shows for each operation: one source for the CLI and the MCP tools."""

from collections.abc import Callable

from agents_dispatcher.application.log_read import LogResult
from agents_dispatcher.application.quarantine_resolution import STILL_HELD, Resolution
from agents_dispatcher.application.reply import Answer, Notice, bounded_notices
from agents_dispatcher.application.run_listing import ListedRun, RunListing
from agents_dispatcher.application.run_queries import ReportResult, WaitResult
from agents_dispatcher.application.settings_admin import SettingsView
from agents_dispatcher.application.storage_report import ReportItem, StorageReport
from agents_dispatcher.domain.routing import Recommendation, Rejected
from agents_dispatcher.domain.run import TerminalReason
from agents_dispatcher.domain.views import RunSummary, StatusView, StopReceipt

READY = "READY"
PENDING = "PENDING"


_CALENDAR_END_S = 253_402_300_799.0  # the last second of the year 9999


def started_payload(summary: RunSummary) -> dict[str, object]:
    """Return what `start` and `route` show for an accepted run."""
    return {"run_id": summary.run_id.value, "state": summary.state.name}


def recommendation_payload(recommendation: Recommendation) -> dict[str, object]:
    """Return what a submission shows when every provider refused and the chain hands off."""
    return recommendation.as_dict()


def rejection_payload(rejected: Rejected) -> dict[str, object]:
    """Return what a submission shows when no provider could take the task."""
    return rejected.as_dict()


def status_payload(view: StatusView) -> dict[str, object]:
    """Return what `status` shows."""
    return view.as_dict()


def stop_payload(receipt: StopReceipt) -> dict[str, object]:
    """Return what `stop` shows."""
    return receipt.as_dict()


def quarantine_payload(resolution: Resolution) -> dict[str, object]:
    """Return what `quarantine resolve` shows: the outcome and the survivors."""
    return {
        "run_id": resolution.run_id.value,
        "outcome": resolution.outcome.value,
        "survivors": [
            {"pid": item.pid, "start_time": item.start_time, "sources": list(item.sources)}
            for item in resolution.survivors
        ],
    }


def wait_payload(result: WaitResult) -> dict[str, object]:
    """Return what `wait` shows: READY when the run ended, else PENDING, with the status."""
    return {"completion": READY if result.ready else PENDING, "status": result.status.as_dict()}


def pending_payload(status: StatusView | None) -> dict[str, object]:
    """Return what `report` shows for a run that has not ended."""
    return {"completion": PENDING, "status": status.as_dict() if status else None}


def report_payload(result: ReportResult, parse_json: Callable[[str], object]) -> dict[str, object]:
    """Return the stored report object of a finished run, or the pending payload.

    The inner layers read no JSON text themselves; the caller passes its parser.
    """
    if result.report_json is None:
        return pending_payload(result.pending)
    stored = parse_json(result.report_json)
    if not isinstance(stored, dict):
        message = "the stored report is not a JSON object"
        raise TypeError(message)
    return stored


def config_show_payload(view: SettingsView, *, explain: bool) -> dict[str, object]:
    """Return what `config show` shows: the user's file, and each key with its value.

    A value is shown as configured, before any location token is expanded, so the answer does not
    depend on the account. The source of a value is named only when it is asked for.
    """
    values: list[dict[str, object]] = []
    for entry in view.entries:
        item: dict[str, object] = {"key": entry.key, "value": entry.value}
        if explain:
            item["source"] = entry.source
        values.append(item)
    return {
        "settings_file": {"path": view.path, "exists": view.exists},
        "effective": view.effective,
        "values": values,
    }


def config_init_payload(path: str) -> dict[str, object]:
    """Return what `config init` shows: the file it created."""
    return {"path": path, "created": True}


def list_payload(listing: RunListing, format_time: Callable[[float], str]) -> dict[str, object]:
    """Return what `list` shows: the runs newest first, how many, the limit and whether it cut.

    The inner layers read no clock or calendar; the caller passes how an epoch time is written.
    """
    return {
        "runs": [_listed_run(run, format_time) for run in listing.runs],
        "count": len(listing.runs),
        "limit": listing.limit,
        "truncated": listing.truncated,
    }


def storage_payload(
    report: StorageReport, format_time: Callable[[float], str], *, preview: bool | None
) -> dict[str, object]:
    """Return what `storage` shows; `preview` None means the report of a removal."""
    totals = report.totals
    payload: dict[str, object] = {
        "items": [_stored_item(item, format_time) for item in report.items],
        "totals": {
            "runs": totals.runs,
            "store_bytes": totals.store_bytes,
            "log_bytes": totals.log_bytes,
            "folder_bytes": totals.folder_bytes,
            "removable_bytes": totals.removable_bytes,
        },
        "failed": [{"path": path, "error": error} for path, error in report.failed],
    }
    if preview is None:
        payload["applied"] = True
        totals_shown = payload["totals"]
        assert isinstance(totals_shown, dict)  # noqa: S101 - built four lines up
        totals_shown["removed_bytes"] = totals.removed_bytes
    elif preview:
        payload["applied"] = False
    return payload


def _action(item: ReportItem) -> str:
    """Say what was done, or what would be: `due` is old enough and not removed by this version."""
    if item.outcome is not None:
        return item.outcome
    if item.gc_removes:
        return "remove"
    return "due" if item.removable else "keep"


def _stored_item(item: ReportItem, format_time: Callable[[float], str]) -> dict[str, object]:
    shown: dict[str, object] = {
        "run_id": None if item.run_id is None else item.run_id.value,
        "kind": item.kind,
        "path": item.path,
        "bytes": item.bytes,
        "action": _action(item),
        "because": item.because.value,
        "only_copy": item.only_copy,
        "ended_at": None if item.ended_at is None else format_time(item.ended_at),
        "removes_at": _date_or_none(item.not_before, format_time),
    }
    if item.error is not None:
        shown["error"] = item.error
    return shown


def _date_or_none(epoch_s: float | None, format_time: Callable[[float], str]) -> str | None:
    """Return the date; None when there is none or it lies beyond the calendar."""
    if epoch_s is None or epoch_s >= _CALENDAR_END_S:
        return None
    return format_time(epoch_s)


def log_payload(result: LogResult, run_id: str | None) -> dict[str, object]:
    """Return what `log` shows: the records as they were written, and what was left out."""
    answer = result.answer
    return {
        "records": [item.record for item in answer.records],
        "count": len(answer.records),
        "limit": result.limit,
        "truncated": answer.truncated,
        "bytes_bound_hit": answer.bytes_bound_hit,
        "source": "daily" if run_id is None else "run",
        "run_id": run_id,
        "damaged": {"count": answer.damaged.count, "where": list(answer.damaged.where)},
        "unknown_version": {
            "count": answer.unknown_version.count,
            "where": list(answer.unknown_version.where),
        },
        "notes": list(answer.notes),
    }


def _listed_run(run: ListedRun, format_time: Callable[[float], str]) -> dict[str, object]:
    """Return one listed run as plain values, its times written by `format_time`."""
    return {
        "run_id": run.run_id.value,
        "task": run.task,
        "task_type": run.task_type,
        "mode": run.mode.value,
        "provider": run.provider,
        "state": run.state.name,
        "reason": run.reason.name if run.reason else None,
        "branch": run.branch,
        "accepted_at": format_time(run.accepted_at),
        "finished_at": None if run.finished_at is None else format_time(run.finished_at),
        "caller_ref": run.caller_ref,
    }


# What each operation answers. `went_well` is read from the typed result, never from the object
# made of it, so it cannot contradict the exit code the command line takes from the same result.

RUN_WITHOUT_REASON = "RUN_WITHOUT_REASON"
LOG_INCOMPLETE = "LOG_INCOMPLETE"
STORAGE_UNREAD = "STORAGE_UNREAD"


def started_answer(summary: RunSummary) -> Answer:
    """Answer a submission that started a run."""
    return Answer(started_payload(summary), went_well=True)


def recommendation_answer(recommendation: Recommendation) -> Answer:
    """Answer a submission that advises the caller to run the task."""
    return Answer(recommendation_payload(recommendation), went_well=True)


def status_answer(view: StatusView) -> Answer:
    """Answer an inspection: showing a failed run is not a failure to show it."""
    return Answer(status_payload(view), went_well=True)


def stop_answer(receipt: StopReceipt) -> Answer:
    """Answer a stop request."""
    return Answer(stop_payload(receipt), went_well=True)


def quarantine_answer(resolution: Resolution) -> Answer:
    """Answer a resolution: a run that stays held is pending; else a follow-up problem counts."""
    warnings = bounded_notices(resolution.warnings, "; standard error has them all")
    went_well = resolution.outcome in STILL_HELD or not warnings
    return Answer(quarantine_payload(resolution), went_well, warnings)


def wait_answer(result: WaitResult) -> Answer:
    """Answer a wait: pending is fine; a finished run is fine only when it completed."""
    payload = wait_payload(result)
    if not result.ready:
        return Answer(payload, went_well=True)
    run = result.status.run
    if run.reason is None:
        notice = Notice(RUN_WITHOUT_REASON, f"run {run.run_id.value} has no reason")
        return Answer(payload, went_well=False, warnings=(notice,))
    return Answer(payload, went_well=run.reason is TerminalReason.COMPLETED)


def report_answer(result: ReportResult, parse_json: Callable[[str], object]) -> Answer:
    """Answer a report: a stored one is fine only when it says the run completed."""
    payload = report_payload(result, parse_json)
    if result.report_json is None:
        return Answer(payload, went_well=True)
    completed = payload.get("terminal_reason") == TerminalReason.COMPLETED.name
    return Answer(payload, went_well=completed)


def followed_answer(report: dict[str, object], reason: TerminalReason) -> Answer:
    """Answer `run`: the reason that gives the exit code also gives `went_well`."""
    return Answer(report, went_well=reason is TerminalReason.COMPLETED)


def config_show_answer(view: SettingsView, *, explain: bool) -> Answer:
    """Answer `config show`."""
    return Answer(config_show_payload(view, explain=explain), went_well=True)


def config_init_answer(path: str) -> Answer:
    """Answer `config init`."""
    return Answer(config_init_payload(path), went_well=True)


def list_answer(listing: RunListing, format_time: Callable[[float], str]) -> Answer:
    """Answer `list`."""
    return Answer(list_payload(listing, format_time), went_well=True)


def storage_answer(
    report: StorageReport, format_time: Callable[[float], str], *, preview: bool | None
) -> Answer:
    """Answer `storage`, `gc` or `gc --apply`; what could not be read is one warning."""
    payload = storage_payload(report, format_time, preview=preview)
    went_well = not any(item.outcome == "failed" for item in report.items)
    if not report.failed:
        return Answer(payload, went_well=went_well)
    message = f"{len(report.failed)} places could not be read; they are named in the answer"
    return Answer(payload, went_well=went_well, warnings=(Notice(STORAGE_UNREAD, message),))


def log_answer(result: LogResult, run_id: str | None) -> Answer:
    """Answer `log`; what the reader had to leave out is one warning."""
    found = result.answer
    payload = log_payload(result, run_id)
    damaged, unknown, notes = found.damaged.count, found.unknown_version.count, len(found.notes)
    if not (damaged or unknown or notes):
        return Answer(payload, went_well=True)
    message = f"left out: {damaged} damaged, {unknown} of an unknown version; {notes} notes"
    return Answer(payload, went_well=True, warnings=(Notice(LOG_INCOMPLETE, message),))
