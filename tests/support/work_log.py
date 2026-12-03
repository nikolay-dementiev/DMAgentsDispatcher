"""A work log with a fixed clock, zone and identity, and a reader of what it wrote."""

import json
from datetime import UTC
from pathlib import Path

from agents_dispatcher.adapters.system.work_log import LogIdentity, WorkLog

NOW = 1796205005.25
IDENTITY = LogIdentity(process_name="agentsd", pid=4242, process_start=1796200000.5, caller=None)
ROTATE_BYTES = 1048576


def make_work_log(directory: str | Path) -> WorkLog:
    """Return a work log below `directory` that reads the same instant every time."""
    return WorkLog(str(directory), UTC, ROTATE_BYTES, lambda: NOW, IDENTITY)


def read_records(directory: str | Path) -> list[dict[str, object]]:
    """Return every record of the daily files below `directory`, oldest file first."""
    records: list[dict[str, object]] = []
    for path in sorted(Path(directory).glob("agentsd-*.log")):
        records.extend(json.loads(line) for line in path.read_text(encoding="utf-8").splitlines())
    return records
