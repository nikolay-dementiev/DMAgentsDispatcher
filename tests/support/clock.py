"""An injected clock for tests: time moves only when the test says so."""


class FakeClock:
    """A monotonic clock that stands still until advanced."""

    def __init__(self, start: float = 0.0) -> None:
        """Start the clock at ``start`` seconds."""
        self._now = start
        self._asleep = 0.0

    @classmethod
    def slept(cls) -> "FakeClock":
        """Return a clock of a machine that has run and slept: its two times differ."""
        clock = cls()
        clock.advance(1000.0)
        clock.suspend(130_000.0)
        return clock

    def now(self) -> float:
        """Return the current time in seconds; reading never moves it."""
        return self._now

    def awake_s(self) -> float:
        """Return the seconds the machine was awake: `now` without the time it slept."""
        return self._now - self._asleep

    def suspend(self, seconds: float) -> None:
        """Let the machine sleep for ``seconds``: `now` moves, the awake time does not."""
        self.advance(seconds)
        self._asleep += seconds

    def advance(self, seconds: float) -> None:
        """Move time forward by ``seconds``; a negative step is a test bug."""
        if seconds < 0:
            message = f"a clock cannot go backwards (got {seconds})"
            raise ValueError(message)
        self._now += seconds
