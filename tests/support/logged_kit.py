"""A reader of the logged processes and a boot identity that answer what they were given."""

from agents_dispatcher.application.ports import LoggedProcesses
from agents_dispatcher.domain.run import RunId


class FixedReader:
    """A reader that returns what it was given."""

    def __init__(self, answer: LoggedProcesses) -> None:
        """Keep the answer."""
        self._answer = answer

    def logged(self, run_id: RunId) -> LoggedProcesses:  # noqa: ARG002 - one answer for all
        """Return the answer."""
        return self._answer


class FixedBoot:
    """A boot identity that is always the same."""

    def __init__(self, value: str | None) -> None:
        """Keep the value."""
        self._value = value

    def boot_id(self) -> str | None:
        """Return the value."""
        return self._value
