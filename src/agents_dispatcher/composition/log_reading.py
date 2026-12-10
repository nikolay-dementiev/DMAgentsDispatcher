"""Wiring of the work log reader, shared by the command line and the MCP server."""

from agents_dispatcher.adapters.system.sqlite_run_lister import SqliteRunDirectory
from agents_dispatcher.adapters.system.work_log_reader import FileLogReader
from agents_dispatcher.application.log_read import LogReading, ReadLog
from agents_dispatcher.application.settings import Settings
from agents_dispatcher.composition.wiring import STORE_FILE


def build_log_reading(settings: Settings, *, answer_bytes: int) -> LogReading:
    """Build the reader of the work log with its own byte bound; it writes and locks nothing."""
    return ReadLog(
        source=FileLogReader(settings.logging_directory, f"{settings.store_path}/outbox"),
        runs=SqliteRunDirectory(
            f"{settings.store_path}/{STORE_FILE}", busy_s=settings.sqlite_busy_s
        ),
        default_items=settings.public_log_default_items,
        max_items=settings.public_log_max_items,
        answer_bytes=answer_bytes,
    )
