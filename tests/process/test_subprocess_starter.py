"""Tests of the process starter with real children: the log comes first, the end is recorded."""

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from datetime import UTC
from pathlib import Path
from typing import Any
from unittest import mock

from agents_dispatcher.adapters.system.process_ledger import WorkLogProcessLedger
from agents_dispatcher.adapters.system.process_table import LibprocProcessTable
from agents_dispatcher.adapters.system.subprocess_starter import SubprocessStarter
from agents_dispatcher.adapters.system.work_log import LogIdentity, WorkLog
from agents_dispatcher.application.errors import ProcessStartError, WorkLogError
from agents_dispatcher.application.ports import PipedProcess, ProcessSpec
from tests.support.hard_timeout import HardTimeoutCase
from tests.support.start_times import start_time_of
from tests.support.whole_file import python_writer

NOW = 1796205005.25
IDENTITY = LogIdentity(process_name="agentsd", pid=4242, process_start=1796200000.5, caller=None)
DAILY = "agentsd-2026-12-02.log"
CHECKS_THE_LOG = (
    "import os, sys, pathlib\n"
    "log = pathlib.Path(sys.argv[1]).read_text()\n"
    "print('process.start' in log, os.environ.get('AGENTSD_PROCESS_ID'))\n"
)


class SubprocessStarterTests(HardTimeoutCase):
    """What a started process finds in the log and in its environment, and what it leaves."""

    def setUp(self) -> None:
        """Make a log in a temporary folder and a starter over it."""
        super().setUp()
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.folder = self.root / "logs"
        self.table = LibprocProcessTable()
        self.starter = self.make_starter(self.folder)

    def make_starter(self, folder: Path) -> SubprocessStarter:
        """Return a starter that writes to `folder`."""
        log = WorkLog(str(folder), UTC, 1048576, lambda: NOW, IDENTITY)
        ledger = WorkLogProcessLedger(
            log, argv_element_bytes=512, excerpt_bytes=64, redaction_patterns=()
        )
        return SubprocessStarter(
            ledger,
            new_process_id=lambda: str(uuid.uuid4()),
            start_time_of=lambda pid: start_time_of(self.table, pid),
            monotonic=time.monotonic,
        )

    def records(self) -> list[dict[str, Any]]:
        """Return every record of the daily file."""
        path = self.folder / DAILY
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_the_start_record_is_on_disk_before_the_child_exists(self) -> None:
        """The child reads the log while it runs and finds its own start record there."""
        spec = ProcessSpec(
            "probe", (sys.executable, "-c", CHECKS_THE_LOG, str(self.folder / DAILY))
        )
        result = self.starter.run(spec)
        self.assertEqual(result.returncode, 0, msg="the child ran")
        self.assertTrue(
            result.stdout.decode().startswith("True "), msg="the record was there first"
        )

    def test_the_child_gets_a_fresh_process_id_each_time_and_the_record_holds_names_only(
        self,
    ) -> None:
        """A UUID in `AGENTSD_PROCESS_ID`, different for two children; no value is written."""
        spec = ProcessSpec(
            "probe",
            (sys.executable, "-c", CHECKS_THE_LOG, str(self.folder / DAILY)),
            environment={"PATH": os.environ["PATH"], "SECRET_VALUE": "do-not-write-me"},
        )
        first = self.starter.run(spec).stdout.decode().split()[1]
        second = self.starter.run(spec).stdout.decode().split()[1]
        self.assertEqual(str(uuid.UUID(first)), first, msg="a UUID")
        self.assertNotEqual(first, second, msg="a fresh id for every child")
        text = (self.folder / DAILY).read_text(encoding="utf-8")
        self.assertNotIn("do-not-write-me", text, msg="no value of the environment is written")
        names = self.records()[0]["exec"]["env_names"]
        self.assertEqual(
            names, ["AGENTSD_PROCESS_ID", "PATH", "SECRET_VALUE"], msg="the names, sorted"
        )

    def test_a_start_record_that_cannot_be_written_starts_no_process(self) -> None:
        """No record, no process: the marker the child would write does not appear."""
        blocked = self.root / "blocked"
        blocked.write_text("a file where the log folder should be", encoding="utf-8")
        marker = self.root / "marker"
        starter = self.make_starter(blocked)
        spec = ProcessSpec(
            "probe",
            (
                sys.executable,
                "-c",
                "import sys, pathlib; pathlib.Path(sys.argv[1]).write_text('x')",
                str(marker),
            ),
        )
        with self.assertRaises(WorkLogError, msg="refused"):
            starter.run(spec)
        self.assertFalse(marker.exists(), msg="the child never ran")

    def test_the_records_name_the_child_and_say_how_it_ended(self) -> None:
        """Start, started with the pid and start time, end with exit code, size and hash."""
        spec = ProcessSpec(
            "probe", (sys.executable, "-c", "print('hello'); raise SystemExit(3)"), run_id="run-1"
        )
        result = self.starter.run(spec)
        start, started, end = self.records()
        self.assertEqual(result.returncode, 3, msg="the exit code is returned")
        self.assertEqual(
            [start["action"], started["action"], end["action"]],
            ["process.start", "process.started", "process.end"],
            msg="the order of the records",
        )
        self.assertEqual(start["data"]["process_id"], end["data"]["process_id"], msg="one id")
        self.assertIsInstance(started["data"]["pid"], int, msg="the pid of the child")
        self.assertEqual(end["result"]["exit_code"], 3, msg="the exit code")
        self.assertEqual(end["result"]["output_bytes"], 6, msg="the output size")
        self.assertEqual(end["author"]["run_id"], "run-1", msg="the run")

    def test_a_child_that_outlives_its_time_is_killed_and_the_end_is_recorded(self) -> None:
        """A bounded run ends in a `ProcessStartError` and a record of the signal."""
        spec = ProcessSpec(
            "probe", (sys.executable, "-c", "import time; time.sleep(300)"), timeout_s=0.5
        )
        with self.assertRaises(ProcessStartError, msg="the time ran out"):
            self.starter.run(spec)
        end = self.records()[-1]
        self.assertEqual(end["action"], "process.end", msg="the end is recorded")
        self.assertEqual(end["result"]["signal"], 9, msg="killed")

    def test_a_command_that_does_not_exist_ends_its_start_record_with_the_start_error(self) -> None:
        """Run, piped and detached alike: a start without an outcome is never left in the log."""
        missing = str(self.root / "no-such-command")
        paths = {
            "run": self.starter.run,
            "start_piped": self.starter.start_piped,
            "start_detached": self.starter.start_detached,
        }
        for name, start in paths.items():
            with self.subTest(path=name):
                before = len(self.records()) if (self.folder / DAILY).exists() else 0
                with self.assertRaises(ProcessStartError, msg="cannot start"):
                    start(ProcessSpec("probe", (missing,)))
                added = self.records()[before:]
                self.assertEqual(
                    [r["action"] for r in added],
                    ["process.start", "process.end"],
                    msg="the intent and its outcome",
                )
                end = added[1]
                self.assertIn(
                    "No such file", end["result"]["excerpt"], msg="the start error is the outcome"
                )
                self.assertIsNone(end["result"]["exit_code"], msg="there was no exit code")

    def test_a_detached_process_leads_its_own_session_and_receives_the_hand_over(self) -> None:
        """Its start and started records exist; the whole input reaches it; it is not waited for."""
        out = self.root / "detached.json"
        script = (
            "import json, os, sys\n"
            "data = sys.stdin.read()\n"
            "seen = {'data': data, 'sid': os.getsid(0), 'pid': os.getpid()}\n"
            f"{python_writer('sys.argv[1]', 'json.dumps(seen)')}\n"
        )
        spec = ProcessSpec("supervisor", (sys.executable, "-c", script, str(out)), cwd="/")
        process = self.starter.start_detached(spec)
        process.hand_over(b"x" * 300_000, 10.0)
        deadline = time.monotonic() + 20.0
        while not out.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        seen = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(len(seen["data"]), 300_000, msg="the whole input, larger than a pipe")
        self.assertEqual(seen["sid"], seen["pid"], msg="the child leads its own session")
        self.assertEqual(process.pid, seen["pid"], msg="the handle names the child")
        self.assertEqual(
            [r["action"] for r in self.records()],
            ["process.start", "process.started"],
            msg="the intent and the identity; the end belongs to whoever waits",
        )

    def test_a_hand_over_that_is_not_read_in_time_kills_the_child(self) -> None:
        """The child never sees the end of a part of its input."""
        spec = ProcessSpec("supervisor", (sys.executable, "-c", "import time; time.sleep(300)"))
        process = self.starter.start_detached(spec)
        with self.assertRaises(ProcessStartError, msg="not read in time"):
            process.hand_over(b"x" * 4_000_000, 0.3)
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            try:
                os.kill(process.pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        self.fail("the child was still alive after the failed hand-over")

    def test_a_detached_start_record_that_cannot_be_written_starts_no_process(self) -> None:
        """Same rule as for a waited process."""
        blocked = self.root / "blocked"
        blocked.write_text("a file where the log folder should be", encoding="utf-8")
        marker = self.root / "marker"
        script = "import sys, pathlib; pathlib.Path(sys.argv[1]).write_text('x')"
        with self.assertRaises(WorkLogError, msg="refused"):
            self.make_starter(blocked).start_detached(
                ProcessSpec("supervisor", (sys.executable, "-c", script, str(marker)))
            )
        time.sleep(0.3)
        self.assertFalse(marker.exists(), msg="the child never ran")

    def test_a_piped_process_takes_text_on_input_reports_on_output_and_inherits_listed_pipes(
        self,
    ) -> None:
        """The way the shim is started: a text pipe each way and one inherited descriptor."""
        read_end, write_end = os.pipe()
        self.addCleanup(os.close, read_end)
        script = (
            "import os, sys\n"
            "os.write(int(sys.argv[1]), b'through the inherited pipe')\n"
            "print('got', sys.stdin.read(), flush=True)\n"
        )
        spec = ProcessSpec(
            "shim", (sys.executable, "-c", script, str(write_end)), pass_fds=(write_end,)
        )
        process = self.starter.start_piped(spec)
        os.close(write_end)
        process.send("hello")
        self.assertEqual(process.stdout.read_line(30.0), "got hello\n", msg="the text round trip")
        self.assertEqual(os.read(read_end, 100), b"through the inherited pipe", msg="the pipe")
        self.assertEqual(process.wait(10.0), 0, msg="the exit status")
        self.assertEqual(process.wait(10.0), 0, msg="a second wait gives the same status")
        self.assertEqual(
            [r["action"] for r in self.records()],
            ["process.start", "process.started", "process.end"],
            msg="the end is recorded when it is waited for",
        )
        self.assertEqual(self.records()[-1]["result"]["output_bytes"], 10, msg="what was read")
        process.stdout.close()

    def piped(self, script: str) -> PipedProcess:
        """Start `script` with pipes; it is killed and its pipe closed after the test."""
        process = self.starter.start_piped(ProcessSpec("shim", (sys.executable, "-c", script)))
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait, 10.0)

        def stop() -> None:
            # macOS refuses a signal to a group whose only member has ended and is not reaped.
            with contextlib.suppress(PermissionError):
                process.kill_group()

        self.addCleanup(stop)

        def close_input() -> None:
            with contextlib.suppress(ValueError):  # the test has sent and closed it already
                process.send("")

        self.addCleanup(close_input)
        return process

    def test_lines_written_at_once_are_each_offered(self) -> None:
        """The second line is not hidden behind the first in the reader."""
        process = self.piped(
            "import os, time\nos.write(1, b'STARTED 1\\nEXIT 0\\n')\ntime.sleep(300)"
        )
        self.assertEqual(process.stdout.read_line(30.0), "STARTED 1\n", msg="the first")
        self.assertEqual(process.stdout.read_line(30.0), "EXIT 0\n", msg="and the second")
        self.assertIsNone(process.stdout.read_line(0.0), msg="then nothing yet")

    def test_part_of_a_line_is_never_a_line(self) -> None:
        """While the child lives it is not offered; at the end of the stream it is dropped."""
        process = self.piped("import os, time\nos.write(1, b'go\\nEXIT 1')\nos.read(0, 1)")
        self.assertEqual(process.stdout.read_line(30.0), "go\n", msg="a whole line")
        self.assertIsNone(process.stdout.read_line(0.1), msg="the rest is not complete")
        process.send("")  # releases the child
        self.assertEqual(process.stdout.read_line(30.0), "", msg="the end, not a status")
        self.assertEqual(process.stdout.read_line(30.0), "", msg="and it stays the end")

    def test_a_line_that_keeps_growing_does_not_extend_the_wait(self) -> None:
        """The bound is for the next complete line, however often bytes arrive."""
        process = self.piped(
            "import os, time\nfor _ in range(600):\n    os.write(1, b'.')\n    time.sleep(0.05)"
        )
        began = time.monotonic()
        self.assertIsNone(process.stdout.read_line(0.5), msg="no complete line")
        self.assertLess(time.monotonic() - began, 20.0, msg="long before the 30 s of bytes")

    def test_a_piped_process_that_does_not_end_in_time_can_be_killed_as_a_group(self) -> None:
        """`wait` names the timeout; `kill_group` ends it; the end is then recorded once."""
        spec = ProcessSpec("shim", (sys.executable, "-c", "import time; time.sleep(300)"))
        process = self.starter.start_piped(spec)
        with self.assertRaises(ProcessStartError, msg="not ended in time"):
            process.wait(0.3)
        process.kill_group()
        self.assertEqual(process.wait(10.0), -9, msg="killed by signal 9")
        ends = [r for r in self.records() if r["action"] == "process.end"]
        self.assertEqual(len(ends), 1, msg="one end record")
        self.assertEqual(ends[0]["result"]["signal"], 9, msg="the signal is recorded")
        process.stdout.close()

    def test_a_timed_out_run_ends_the_whole_group_of_the_child_not_only_the_child(self) -> None:
        """A grandchild that holds on after the child is killed is a process nobody owns."""
        pidfile = self.root / "grandchild.pid"
        script = f"sleep 300 & echo $! > {pidfile}; wait"
        spec = ProcessSpec("probe", ("/bin/sh", "-c", script), timeout_s=1.5)
        with self.assertRaises(ProcessStartError, msg="the time ran out"):
            self.starter.run(spec)
        grandchild = int(pidfile.read_text(encoding="utf-8"))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.kill(grandchild, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        os.kill(grandchild, 9)
        self.fail("the grandchild was still alive after the run timed out")

    def test_the_output_of_a_piped_child_is_read_as_utf_8_whatever_the_locale(self) -> None:
        """The end record describes what the child wrote; a locale must not change the reading."""
        real = subprocess.Popen
        seen: list[dict[str, Any]] = []

        def spy(*args: Any, **kwargs: Any) -> "subprocess.Popen[str]":  # noqa: ANN401
            seen.append(kwargs)
            return real(*args, **kwargs)

        with mock.patch.object(subprocess, "Popen", spy):
            child = self.starter.start_piped(ProcessSpec("probe", (sys.executable, "-c", "pass")))
        child.wait(10)
        self.assertEqual(seen[0].get("encoding"), "utf-8", msg="the encoding is named")
        self.assertEqual(seen[0].get("errors"), "replace", msg="bad bytes do not raise")


class EndRecordFaultTests(HardTimeoutCase):
    """A log that dies after the child ran must not discard what the child produced."""

    def setUp(self) -> None:
        """Make a starter whose ledger writes the start but cannot write an end."""
        super().setUp()
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        table = LibprocProcessTable()
        log = WorkLog(str(Path(scratch.name) / "logs"), UTC, 1048576, lambda: NOW, IDENTITY)
        ledger = WorkLogProcessLedger(
            log, argv_element_bytes=512, excerpt_bytes=64, redaction_patterns=()
        )

        class NoEnd:
            """Delegates to the real ledger, except that the end cannot be written."""

            def __init__(self, ledger: Any) -> None:  # noqa: ANN401
                self._ledger = ledger

            def __getattr__(self, name: str) -> Any:  # noqa: ANN401
                return getattr(self._ledger, name)

            def ended(self, *_args: Any, **_kwargs: Any) -> None:  # noqa: ANN401
                message = "the log is full"
                raise WorkLogError(message)

        self.starter = SubprocessStarter(
            NoEnd(ledger),
            new_process_id=lambda: str(uuid.uuid4()),
            start_time_of=lambda pid: start_time_of(table, pid),
            monotonic=time.monotonic,
        )

    def test_a_result_is_returned_when_only_its_end_record_could_not_be_written(self) -> None:
        """The child ran and produced a result; losing a line about it must not lose the result."""
        result = self.starter.run(ProcessSpec("probe", (sys.executable, "-c", "print('done')")))
        self.assertEqual(result.returncode, 0, msg="the status survives")
        self.assertEqual(result.stdout.strip(), b"done", msg="the output survives")

    def test_a_timeout_stays_a_timeout_when_its_end_record_could_not_be_written(self) -> None:
        """The caller must see why the run ended, not the log fault that came after."""
        spec = ProcessSpec(
            "probe", (sys.executable, "-c", "import time; time.sleep(300)"), timeout_s=0.5
        )
        with self.assertRaises(ProcessStartError, msg="the time ran out"):
            self.starter.run(spec)


if __name__ == "__main__":
    unittest.main()
