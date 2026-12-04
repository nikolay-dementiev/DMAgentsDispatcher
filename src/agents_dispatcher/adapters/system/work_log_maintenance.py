"""The upkeep of the work log: the retention pass and the writer of the command line's actions.

The pass says what it did in the log itself: a count when files went, and one warning for every
file that could not be removed, so a log that does not shrink is never a silent one.
"""

from collections.abc import Mapping

from agents_dispatcher.adapters.system.decision_log import RecordWriter, write_record
from agents_dispatcher.adapters.system.log_record import RecordKind, RecordLevel
from agents_dispatcher.adapters.system.work_log_retention import apply_retention


class FileActionLog:
    """Writes one record per action of the command line."""

    def __init__(self, log: RecordWriter) -> None:
        """Remember the work log."""
        self._log = log

    def record(self, action: str, data: Mapping[str, object]) -> None:
        """Write the action; raise `DecisionLogError` when it cannot be written."""
        write_record(self._log, RecordKind.ACTION, RecordLevel.INFO, "cli", action, data=dict(data))


def run_retention(
    directory: str,
    retention_days: int,
    now_s: float,
    log: RecordWriter,
    kept_runs: frozenset[str] | None = frozenset(),
) -> None:
    """Remove the old files of the log folder and record the result.

    The runs in `kept_runs` keep their files; `None` says they could not be found out. A record
    that cannot be written raises `DecisionLogError`, like any other.
    """
    report = apply_retention(directory, now_s, retention_days, kept_runs)
    for path, error in report.failed:
        write_record(
            log,
            RecordKind.LOG_FAILURE,
            RecordLevel.WARNING,
            "retention",
            "log.retention_failed",
            data={"path": str(path), "error": error},
        )
    if report.removed or report.failed:
        write_record(
            log,
            RecordKind.ACTION,
            RecordLevel.INFO,
            "retention",
            "log.retention",
            data={"removed": len(report.removed), "failed": len(report.failed)},
        )
