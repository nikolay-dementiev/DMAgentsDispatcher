"""The payloads a front end shows for each operation: one source for the CLI and the MCP tools."""

from collections.abc import Callable

from agents_dispatcher.application.log_read import LogResult
from agents_dispatcher.application.quarantine_resolution import Resolution
from agents_dispatcher.application.reply import Notice
from agents_dispatcher.application.reply_rules import QUARANTINE_FOLLOW_UP
from agents_dispatcher.application.run_listing import ListedRun, RunListing
from agents_dispatcher.application.run_queries import ReportResult, WaitResult
from agents_dispatcher.application.settings_admin import SettingsView
from agents_dispatcher.domain.routing import Recommendation, Rejected
from agents_dispatcher.domain.views import RunSummary, StatusView, StopReceipt

READY = "READY"
PENDING = "PENDING"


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


def quarantine_notices(resolution: Resolution) -> tuple[Notice, ...]:
    """Return the warnings of a resolution: what went wrong after it took effect."""
    return tuple(Notice(QUARANTINE_FOLLOW_UP, warning) for warning in resolution.warnings)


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
    }
