"""The one place where the SDK starts a process and waits for it, with a record on each side.

The start record is written before the child exists: when it cannot be written no process is
started. A child gets a fresh `AGENTSD_PROCESS_ID` in its environment, which a later cleanup can
match against the log. A command is an argument array, never a shell line.
"""

import contextlib
import os
import select
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from typing import IO, Any

from agents_dispatcher.adapters.system.log_excerpt import digest_of
from agents_dispatcher.application.errors import ProcessStartError, WorkLogError
from agents_dispatcher.application.ports import (
    LineStream,
    PipedProcess,
    ProcessLedger,
    ProcessResult,
    ProcessSpec,
    StartedProcess,
)
from agents_dispatcher.domain.attribution import PROCESS_ID_ENV

WRITE_CHUNK = 65536
READ_CHUNK = 4096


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
        environment[PROCESS_ID_ENV] = process_id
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
                start_new_session=True,
            )
        except OSError as error:
            raise self._start_failed(spec, process_id, began, error) from error
        try:
            self._ledger.started(spec, process_id, child.pid, self._start_time_of(child.pid))
        except BaseException:
            _kill_group(child)
            child.communicate()
            raise
        try:
            stdout, stderr = child.communicate(spec.stdin, timeout=spec.timeout_s)
        except subprocess.TimeoutExpired as error:
            _kill_group(child)  # a grandchild would otherwise hold the pipes and outlive the run
            stdout, stderr = child.communicate()
            message = f"{spec.argv[0]} did not end within {spec.timeout_s} seconds"
            lost = self._end_quietly(spec, process_id, None, signal.SIGKILL, began, stdout + stderr)
            raise ProcessStartError(message + lost) from error
        self._end_quietly(spec, process_id, child.returncode, None, began, stdout + stderr)
        return ProcessResult(child.returncode, stdout, stderr)

    def start_piped(self, spec: ProcessSpec) -> PipedProcess:
        """Write the start record, start the child with text pipes and return its handle."""
        process_id = self._new_process_id()
        environment = dict(os.environ if spec.environment is None else spec.environment)
        environment[PROCESS_ID_ENV] = process_id
        self._ledger.starting(spec, process_id, sorted(environment))
        began = self._monotonic()
        try:
            child = subprocess.Popen(  # noqa: S603 - argument array, no shell
                list(spec.argv),
                cwd=spec.cwd,
                env=environment,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
                encoding="utf-8",  # not the locale: the end record must describe what was written
                errors="replace",
                pass_fds=spec.pass_fds,
                start_new_session=True,
            )
        except OSError as error:
            raise self._start_failed(spec, process_id, began, error) from error
        try:
            self._ledger.started(spec, process_id, child.pid, self._start_time_of(child.pid))
        except BaseException:
            _abandon(child)
            raise
        return _PipedChild(
            child,
            process_id,
            lambda status, output: self._end(spec, process_id, status, None, began, output),
        )

    def start_detached(self, spec: ProcessSpec) -> StartedProcess:
        """Write the start record, start the child in its own session and return its handle."""
        process_id = self._new_process_id()
        environment = dict(os.environ if spec.environment is None else spec.environment)
        environment[PROCESS_ID_ENV] = process_id
        self._ledger.starting(spec, process_id, sorted(environment))
        began = self._monotonic()
        try:
            child = subprocess.Popen(  # noqa: S603 - argument array, no shell
                list(spec.argv),
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=environment,
                cwd=spec.cwd,
                close_fds=True,
                start_new_session=True,
            )
        except OSError as error:
            raise self._start_failed(spec, process_id, began, error) from error
        try:
            self._ledger.started(spec, process_id, child.pid, self._start_time_of(child.pid))
        except BaseException:
            _abandon(child)
            raise
        return _DetachedChild(child)

    def _start_failed(
        self, spec: ProcessSpec, process_id: str, began: float, error: OSError
    ) -> ProcessStartError:
        """Close the start record of a child that never existed, and return the error to raise.

        The error text is the outcome in the end record, so the log never holds a start without
        one. A record that cannot be written is told in the error, which is raised anyway.
        """
        message = f"{spec.argv[0]} could not be started: {error}"
        lost = self._end_quietly(spec, process_id, None, None, began, str(error).encode())
        return ProcessStartError(message + lost)

    def _end_quietly(  # noqa: PLR0913, PLR0917 - one value per member of the end record
        self,
        spec: ProcessSpec,
        process_id: str,
        returncode: int | None,
        signal_number: int | None,
        began: float,
        output: bytes,
    ) -> str:
        """Write the end record of a child that already ran; return a text when it was lost.

        The child's result is real whether or not the line about it could be written, so a log
        fault here must not replace it. It goes to standard error, and a caller that has an error
        of its own to raise appends the returned text to it.
        """
        try:
            self._end(spec, process_id, returncode, signal_number, began, output)
        except WorkLogError as error:
            sys.stderr.write(f"the end of {spec.component} could not be recorded: {error}\n")
            return f" (its end record could not be written: {error})"
        return ""

    def _end(  # noqa: PLR0913, PLR0917 - one value per member of the end record
        self,
        spec: ProcessSpec,
        process_id: str,
        returncode: int | None,
        signal_number: int | None,
        began: float,
        output: bytes,
    ) -> None:
        """Write the end record; a negative return code is the signal that ended the child."""
        exit_code = returncode
        if returncode is not None and returncode < 0:
            exit_code, signal_number = None, -returncode
        self._ledger.ended(
            spec,
            process_id,
            returncode=exit_code,
            signal=signal_number,
            duration_s=self._monotonic() - began,
            output=digest_of(output),
        )


class _DetachedChild:
    """The handle of a detached child: its pid and the bounded hand-over of its input."""

    def __init__(self, child: "subprocess.Popen[bytes]") -> None:
        """Keep the child and reap it in a thread if it ends while the caller still lives."""
        self._child = child
        threading.Thread(target=child.wait, daemon=True).start()

    @property
    def pid(self) -> int:
        """Return the process id of the child."""
        return self._child.pid

    def hand_over(self, data: bytes, timeout_s: float) -> None:
        """Write all of `data` within the bound, then close standard input."""
        stream = self._child.stdin
        if stream is None:
            message = "the child has no standard input"
            raise ProcessStartError(message)
        try:
            self._write_all(stream.fileno(), data, timeout_s)
        except BaseException as error:
            # Closing the input would end the data early, and the child would run on a part of
            # it. Whatever stops the hand-over, kill the child first; one that is already gone
            # is fine. The failure goes on, an interrupt unchanged.
            with contextlib.suppress(OSError):
                self._child.kill()
            if isinstance(error, OSError):
                message = f"the input of the child could not be written: {error}"
                raise ProcessStartError(message) from error
            raise
        finally:
            with contextlib.suppress(OSError):  # a child that died closed the pipe already
                stream.close()

    @staticmethod
    def _write_all(descriptor: int, data: bytes, timeout_s: float) -> None:
        """Write all of the data to a pipe within the bound; raise `OSError` otherwise."""
        os.set_blocking(descriptor, False)
        deadline = time.monotonic() + timeout_s
        view = memoryview(data)
        while view:
            left = deadline - time.monotonic()
            if left <= 0:
                message = "the child did not read its input in time"
                raise OSError(message)
            _, writable, _ = select.select([], [descriptor], [], min(left, 1.0))
            if writable:
                written = os.write(descriptor, view[:WRITE_CHUNK])
                view = view[written:]


class _Recording:
    """The output of a piped child, remembering what was read for the end record.

    It reads the descriptor itself and is the only reader of it: the text stream of the child
    is never read, so nothing is held anywhere but here.
    """

    def __init__(self, stream: IO[str]) -> None:
        """Wrap the stream."""
        self._stream = stream
        self._held = bytearray()
        self._ended = False
        self.seen = bytearray()

    def read_line(self, timeout_s: float) -> str | None:
        """Return the next complete line, `None` for none yet, or an empty string at the end."""
        deadline = time.monotonic() + timeout_s
        while (end := self._held.find(b"\n")) < 0:
            if self._ended:
                return ""
            left = max(deadline - time.monotonic(), 0.0)
            if not self._read_within(left) or (left == 0.0 and not self._ended_a_line()):
                return None
        line = bytes(self._held[: end + 1])
        del self._held[: end + 1]
        return line.decode("utf-8", errors="replace")

    def _ended_a_line(self) -> bool:
        """Return whether there is a line, or the end, to tell about."""
        return self._ended or b"\n" in self._held

    def _read_within(self, timeout_s: float) -> bool:
        """Take what the child has written; return `False` when nothing came in time."""
        descriptor = self._stream.fileno()
        readable, _, _ = select.select([descriptor], [], [], timeout_s)
        if not readable:
            return False
        chunk = os.read(descriptor, READ_CHUNK)
        self.seen.extend(chunk)
        self._held.extend(chunk)
        self._ended = not chunk
        return True

    def close(self) -> None:
        """Close the stream."""
        self._stream.close()


class _PipedChild:
    """The handle of a piped child: feed it, read it, wait for it, kill its group."""

    def __init__(
        self,
        child: "subprocess.Popen[str]",
        process_id: str,
        on_end: Callable[[int, bytes], None],
    ) -> None:
        """Keep the child, its id and what to do when its end is first known."""
        self._child = child
        self._process_id = process_id
        self._on_end = on_end
        self._ended = False
        self._output = _Recording(child.stdout) if child.stdout is not None else None

    @property
    def pid(self) -> int:
        """Return the process id of the child."""
        return self._child.pid

    @property
    def process_id(self) -> str:
        """Return the id of the child."""
        return self._process_id

    @property
    def stdout(self) -> LineStream:
        """Return the output of the child."""
        if self._output is None:
            message = "the child has no standard output"
            raise ProcessStartError(message)
        return self._output

    def send(self, text: str) -> None:
        """Write all of the text to the input and close it."""
        stream = self._child.stdin
        if stream is None:
            message = "the child has no standard input"
            raise ProcessStartError(message)
        try:
            stream.write(text)
            stream.close()
        except OSError as error:
            message = f"the input of the child could not be written: {error}"
            raise ProcessStartError(message) from error

    def wait(self, timeout_s: float) -> int:
        """Return the exit status; record the end once."""
        try:
            status = self._child.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired as error:
            message = f"the child did not end within {timeout_s} seconds"
            raise ProcessStartError(message) from error
        if not self._ended:
            self._ended = True
            seen = bytes(self._output.seen) if self._output is not None else b""
            self._on_end(status, seen)
        return status

    def kill_group(self) -> None:
        """Kill the whole group of the child."""
        with contextlib.suppress(ProcessLookupError):  # the group may have just ended
            os.killpg(self._child.pid, signal.SIGKILL)


def _kill_group(child: "subprocess.Popen[Any]") -> None:
    """Kill the child's whole process group; a group that has just ended is fine."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(child.pid, signal.SIGKILL)


def _abandon(child: "subprocess.Popen[Any]") -> None:
    """End a child that could not be recorded: kill its group, close its pipes and reap it."""
    _kill_group(child)
    for stream in (child.stdin, child.stdout, child.stderr):
        if stream is not None:
            with contextlib.suppress(OSError):
                stream.close()
    child.wait()
