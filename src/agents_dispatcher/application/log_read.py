"""Reading the work log back: the failure a reader can meet."""


class LogUnreadableError(Exception):
    """A work log file or folder exists but cannot be read; the message names it."""
