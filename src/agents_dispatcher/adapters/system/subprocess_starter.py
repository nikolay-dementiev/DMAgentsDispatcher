"""The one place where the SDK starts a process and waits for it, with a record on each side.

The start record is written before the child exists: when it cannot be written no process is
started. A child gets a fresh `AGENTSD_PROCESS_ID` in its environment, which a later cleanup can
match against the log. A command is an argument array, never a shell line.
"""

import os
import subprocess
from collections.abc import Callable

from agents_dispatcher.application.errors import ProcessStartError
from agents_dispatcher.application.ports import ProcessLedger, ProcessResult, ProcessSpec

PROCESS_ID_VARIABLE = "AGENTSD_PROCESS_ID"
KILL_SIGNAL = 9


class SubprocessStarter:
    """Implements `ProcessStarter` over `subprocess`."""

    def __init__(
        self,
        ledger: ProcessLedger,
        *,
        new_process_id: Callable[[], str],
        start_time_of: Callable[[int], float | None],
        monotonic: Callable[[], float],
    ) -> None:
        """Keep the ledger and the three readings the starter needs."""
        self._ledger = ledger
        self._new_process_id = new_process_id
        self._start_time_of = start_time_of
        self._monotonic = monotonic

    def run(self, spec: ProcessSpec) -> ProcessResult:
        """Write the start record, start the child, wait for it and write its end record."""
        process_id = self._new_process_id()
        environment = dict(os.environ if spec.environment is None else spec.environment)
        environment[PROCESS_ID_VARIABLE] = process_id
        self._ledger.starting(spec, process_id, sorted(environment))
        began = self._monotonic()
        try:
            child = subprocess.Popen(  # noqa: S603 - argument array, no shell
                list(spec.argv),
                cwd=spec.cwd,
                env=environment,
                stdin=subprocess.PIPE if spec.stdin is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as error:
            message = f"{spec.argv[0]} could not be started: {error}"
            raise ProcessStartError(message) from error
        try:
            self._ledger.started(spec, process_id, child.pid, self._start_time_of(child.pid))
        except BaseException:
            child.kill()
            child.communicate()
            raise
        try:
            stdout, stderr = child.communicate(spec.stdin, timeout=spec.timeout_s)
        except subprocess.TimeoutExpired as error:
            child.kill()
            stdout, stderr = child.communicate()
            self._end(spec, process_id, None, KILL_SIGNAL, began, stdout + stderr)
            message = f"{spec.argv[0]} did not end within {spec.timeout_s} seconds"
            raise ProcessStartError(message) from error
        self._end(spec, process_id, child.returncode, None, began, stdout + stderr)
        return ProcessResult(child.returncode, stdout, stderr)

    def _end(  # noqa: PLR0913, PLR0917 - one value per member of the end record
        self,
        spec: ProcessSpec,
        process_id: str,
        returncode: int | None,
        signal: int | None,
        began: float,
        output: bytes,
    ) -> None:
        """Write the end record; a negative return code is the signal that ended the child."""
        exit_code = returncode
        if returncode is not None and returncode < 0:
            exit_code, signal = None, -returncode
        self._ledger.ended(
            spec,
            process_id,
            returncode=exit_code,
            signal=signal,
            duration_s=self._monotonic() - began,
            output=output,
        )
