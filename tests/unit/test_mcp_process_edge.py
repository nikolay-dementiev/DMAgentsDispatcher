"""Tests of the process edge of the MCP server: its log, its signals and its stdio."""

import os
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from agents_dispatcher.adapters.system.decision_log import FileMcpLog
from agents_dispatcher.adapters.system.stdio_claim import ShutdownSignals
from agents_dispatcher.application.errors import WorkLogError
from tests.support.work_log import make_work_log, read_records

SECOND_CALL = 2
CLAIM_SCRIPT = """
import os, stat, subprocess, sys
from agents_dispatcher.adapters.system.stdio_claim import claim_stdio
claimed = claim_stdio()
print("stray print")
os.write(1, b"raw fd1\\n")
subprocess.run(["sh", "-c", "echo child output"], check=False)
os.write(claimed.out_fd, b"frame\\n")
os.write(claimed.out_fd, b"stdin:" + os.read(claimed.in_fd, 100) + b"\\n")
null = stat.S_ISCHR(os.fstat(0).st_mode) and os.read(0, 100) == b""
os.write(claimed.out_fd, b"fd0-null:" + str(null).encode() + b"\\n")
sys.stderr.flush()
"""


class FileMcpLogTests(unittest.TestCase):
    """One line per event, in the SDK log, without anything the caller sent."""

    def setUp(self) -> None:
        """Make a private folder."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name) / "logs"
        self.warnings: list[str] = []

    def log(self) -> FileMcpLog:
        """Build the log over the folder."""
        return FileMcpLog(make_work_log(self.directory), self.warnings.append)

    def test_an_event_is_one_record_with_the_mcp_component(self) -> None:
        """The event and its detail, in a private file."""
        self.log().record("SERVE_START", "transport=own version=1.2.3")
        (record,) = read_records(self.directory)
        self.assertEqual(record["action"], "mcp.event", msg="the action")
        self.assertEqual(record["author"]["component"], "mcp", msg="the component")  # type: ignore[index]
        self.assertEqual(
            record["data"],
            {"event": "SERVE_START", "detail": "transport=own version=1.2.3"},
            msg="event and detail",
        )
        (path,) = self.directory.glob("agentsd-*.log")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600, msg="private file")

    def test_a_detail_with_line_breaks_stays_on_one_line(self) -> None:
        """A log line is never split by its content."""
        self.log().record("TOOL", "a\nb\r\nc")
        (path,) = self.directory.glob("agentsd-*.log")
        self.assertEqual(len(path.read_text(encoding="utf-8").splitlines()), 1, msg="one line")
        (record,) = read_records(self.directory)
        self.assertEqual(record["data"]["detail"], "a\nb\r\nc", msg="kept, escaped")  # type: ignore[index]

    def test_an_unwritable_log_warns_once_and_never_raises(self) -> None:
        """The server must not die of its log, and the failure must not be silent."""
        self.directory.parent.mkdir(parents=True, exist_ok=True)
        self.directory.write_text("a file where the folder should be", encoding="utf-8")
        log = self.log()
        log.record("TOOL", "x")
        log.record("TOOL", "y")
        self.assertEqual(len(self.warnings), 1, msg="warned once")
        self.assertIn("agentsd-", self.warnings[0], msg="names the file")


class FileMcpLogPolicyTests(unittest.TestCase):
    """Under `fail_closed` a server whose log cannot be written is told to stop."""

    def setUp(self) -> None:
        """Make a folder that the log cannot use: a file holds its name."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name) / "logs"
        self.directory.write_text("a file where the folder should be", encoding="utf-8")
        self.stops = 0

    def stop(self) -> None:
        """Count the calls of the stop callback."""
        self.stops += 1

    def test_a_failed_event_calls_the_stop_callback_and_marks_the_log_failed(self) -> None:
        """The first lost event asks the server to shut down; the flag says why it ended."""
        log = FileMcpLog(make_work_log(self.directory), lambda _text: None, on_failure=self.stop)
        self.assertFalse(log.failed, msg="nothing failed yet")
        log.record("TOOL", "x")
        self.assertEqual(self.stops, 1, msg="the server was told to stop")
        self.assertTrue(log.failed, msg="and the log remembers that it failed")

    def test_a_written_event_does_not_call_the_stop_callback(self) -> None:
        """A working log never stops the server."""
        self.directory.unlink()
        log = FileMcpLog(make_work_log(self.directory), lambda _text: None, on_failure=self.stop)
        log.record("TOOL", "x")
        self.assertEqual(self.stops, 0, msg="no stop")
        self.assertFalse(log.failed, msg="no failure")


class ShutdownSignalsTests(unittest.TestCase):
    """Signals set the shutdown event and nothing else."""

    def test_sigterm_sets_the_event_and_the_old_handler_returns(self) -> None:
        """Entering installs, leaving restores."""
        event = threading.Event()
        before = signal.getsignal(signal.SIGTERM)
        with ShutdownSignals(event):
            os.kill(os.getpid(), signal.SIGTERM)
            self.assertTrue(event.wait(2), msg="the event was set by SIGTERM")
        self.assertEqual(signal.getsignal(signal.SIGTERM), before, msg="handler restored")

    def test_sighup_and_sigint_also_end_the_server(self) -> None:
        """The terminal going away and Ctrl-C."""
        for number in (signal.SIGHUP, signal.SIGINT):
            event = threading.Event()
            with ShutdownSignals(event):
                os.kill(os.getpid(), number)
                self.assertTrue(event.wait(2), msg=f"{number.name} sets the event")


class ClaimStdioTests(unittest.TestCase):
    """Only the server's own frames may reach standard output."""

    def test_stray_writes_go_to_standard_error_and_frames_stay_clean(self) -> None:
        """A print, a raw write to fd 1 and a child's output must not reach the client."""
        done = subprocess.run(  # noqa: S603 - fixed interpreter and script
            [sys.executable, "-c", CLAIM_SCRIPT],
            input=b"hello",
            capture_output=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(done.returncode, 0, msg=done.stderr.decode())
        self.assertEqual(
            done.stdout,
            b"frame\nstdin:hello\nfd0-null:True\n",
            msg="standard output holds exactly what went through the claimed descriptor",
        )
        for stray in (b"stray print", b"raw fd1", b"child output"):
            self.assertIn(stray, done.stderr, msg=f"{stray!r} went to standard error")


class FileMcpLogHardeningTests(unittest.TestCase):
    """The log cannot take the server down, whatever it is given."""

    def test_text_that_cannot_be_encoded_is_written_escaped(self) -> None:
        """A lone surrogate in a client name must not raise."""
        collected: list[str] = []
        with tempfile.TemporaryDirectory() as directory:
            FileMcpLog(make_work_log(directory), collected.append).record(
                "INITIALIZED", "client=\ud800/1"
            )
            (record,) = read_records(directory)
        self.assertEqual(record["data"]["event"], "INITIALIZED", msg="the record was written")  # type: ignore[index]

    def test_a_warning_that_raises_is_not_propagated(self) -> None:
        """A closed standard error must not turn a log failure into a crash."""
        with tempfile.TemporaryDirectory() as directory:
            blocked = Path(directory) / "file"
            blocked.write_text("x", encoding="utf-8")

            def broken(text: str) -> None:
                raise BrokenPipeError(text)

            FileMcpLog(make_work_log(blocked), broken).record("TOOL", "x")

    def test_failures_after_the_first_are_still_reported_when_the_log_recovers(self) -> None:
        """The warning names how many lines were lost once a write succeeds again."""
        warnings: list[str] = []
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "logs"
            target.write_text("blocker", encoding="utf-8")
            log = FileMcpLog(make_work_log(target), warnings.append)
            log.record("TOOL", "a")
            log.record("TOOL", "b")
            target.unlink()
            log.record("TOOL", "c")
            records = read_records(target)
        gaps = [r for r in records if r["action"] == "mcp.log_gap"]
        self.assertEqual(
            [r["data"] for r in gaps], [{"lost": 2}], msg="the gap is written to the log itself"
        )
        self.assertEqual(gaps[0]["kind"], "log_failure", msg="as a log failure")

    def test_a_failed_event_after_a_written_gap_is_counted_once_and_not_warned_again(self) -> None:
        """The gap record resets the count only when the event after it is written too."""
        warnings: list[str] = []
        with tempfile.TemporaryDirectory() as directory:
            work_log = make_work_log(Path(directory) / "logs")
            log = FileMcpLog(work_log, warnings.append)
            real_write = work_log.write
            fail = {"on": True}

            def flaky(*args: object, **kwargs: object) -> None:
                if fail["on"]:
                    message = "disk full"
                    raise WorkLogError(message)
                real_write(*args, **kwargs)  # type: ignore[arg-type]

            work_log.write = flaky  # type: ignore[method-assign]
            log.record("TOOL", "a")
            fail["on"] = False
            calls = {"n": 0}

            def second_fails(*args: object, **kwargs: object) -> None:
                calls["n"] += 1
                if calls["n"] == SECOND_CALL:
                    message = "disk full again"
                    raise WorkLogError(message)
                real_write(*args, **kwargs)  # type: ignore[arg-type]

            work_log.write = second_fails  # type: ignore[method-assign]
            log.record("TOOL", "b")
            fail["on"] = False
            work_log.write = real_write  # type: ignore[method-assign]
            log.record("TOOL", "c")
            gaps = [
                r for r in read_records(Path(directory) / "logs") if r["action"] == "mcp.log_gap"
            ]
        self.assertEqual(len(warnings), 1, msg="warned once")
        self.assertEqual([g["data"] for g in gaps][-1], {"lost": 2}, msg="both losses are counted")


if __name__ == "__main__":
    unittest.main()
