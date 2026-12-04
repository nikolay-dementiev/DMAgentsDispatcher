"""Tests of reading back the processes a run's work log says were started."""

import tempfile
import unittest
from datetime import UTC
from pathlib import Path

from agents_dispatcher.adapters.system.process_ledger import WorkLogProcessLedger
from agents_dispatcher.adapters.system.run_log_reader import RunLogProcessReader
from agents_dispatcher.adapters.system.work_log import LogIdentity, WorkLog
from agents_dispatcher.application.ports import ProcessSpec
from agents_dispatcher.domain.attribution import LoggedProcess
from agents_dispatcher.domain.run import RunId

RUN = RunId("6d1c0e5a-0000-4000-8000-000000000001")
OTHER = RunId("6d1c0e5a-0000-4000-8000-000000000002")
BOOT = "6d1c0e5a-0000-4000-8000-0000000000b1"
IDENTITY = LogIdentity(
    process_name="agentsd", pid=4242, process_start=1796200000.5, caller=None, boot_id=BOOT
)


class RunLogReaderTests(unittest.TestCase):
    """What a reader makes of the files a work log wrote."""

    def setUp(self) -> None:
        """Make a log in a temporary folder, a ledger over it and a reader of the folder."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name) / "logs"
        log = WorkLog(str(self.folder), UTC, 1048576, lambda: 1796205005.25, IDENTITY)
        self.ledger = WorkLogProcessLedger(
            log, argv_element_bytes=64, excerpt_bytes=64, redaction_patterns=()
        )
        self.reader = RunLogProcessReader(str(self.folder))

    def started(self, run: RunId, pid: int, start: float | None, process_id: str) -> None:
        """Write the record of a process that was seen to start."""
        spec = ProcessSpec("git", ("git", "status"), run_id=run.value)
        self.ledger.started(spec, process_id, pid, start)

    def test_a_started_record_is_read_back_with_the_boot_of_its_writer(self) -> None:
        """The pid, the start time, the boot and the process id are what a cleanup matches."""
        self.started(RUN, 300, 1796205000.5, "p-1")
        found = self.reader.logged(RUN)
        self.assertEqual(
            found.processes,
            (LoggedProcess(pid=300, start_time=1796205000.5, boot_id=BOOT, process_id="p-1"),),
            msg="the identity as logged",
        )
        self.assertIsNone(found.problem, msg="the log was read whole")

    def test_only_the_records_of_the_run_are_read(self) -> None:
        """Another run's processes are never this run's to end."""
        self.started(RUN, 300, 1.0, "p-1")
        self.started(OTHER, 301, 2.0, "p-2")
        self.assertEqual(
            [item.pid for item in self.reader.logged(RUN).processes], [300], msg="its own only"
        )

    def test_a_run_that_logged_nothing_gives_nothing_and_no_problem(self) -> None:
        """No file is not a fault: the run may never have started a process."""
        found = self.reader.logged(RUN)
        self.assertEqual((found.processes, found.problem), ((), None), msg="nothing to say")

    def test_a_line_that_cannot_be_read_is_named_and_the_rest_is_kept(self) -> None:
        """A damaged line adds nothing, and the reader says so."""
        self.started(RUN, 300, 1.0, "p-1")
        path = self.folder / "runs" / RUN.value / "run.log"
        with path.open("a", encoding="utf-8") as handle:
            handle.write("{not json\n")
        found = self.reader.logged(RUN)
        self.assertEqual([item.pid for item in found.processes], [300], msg="the good line stays")
        self.assertIn("run.log", str(found.problem), msg="the problem names the file")

    def append(self, data: bytes) -> None:
        """Append raw bytes to the run's log file."""
        path = self.folder / "runs" / RUN.value / "run.log"
        with path.open("ab") as handle:
            handle.write(data)

    def test_lines_that_make_the_parser_fail_in_other_ways_are_named_and_the_rest_is_kept(
        self,
    ) -> None:
        """A huge number, deep nesting or an overflowing time never stop the reader."""
        self.started(RUN, 300, 1.0, "p-1")
        started = b'{"action": "process.started", "author": {}, "data": '
        self.append(b'{"action": "x", "v": ' + b"9" * 5000 + b"}\n")
        self.append(b"[" * 100000 + b"]" * 100000 + b"\n")
        self.append(
            started + b'{"pid": 5, "process_start": ' + b"9" * 400 + b', "process_id": "p"}}\n'
        )
        found = self.reader.logged(RUN)
        self.assertEqual([item.pid for item in found.processes], [300], msg="the good line stays")
        self.assertIn("line 2", str(found.problem), msg="the huge number is named")
        self.assertIn("line 3", str(found.problem), msg="the deep nesting is named")
        self.assertIn("line 4", str(found.problem), msg="the overflowing time is named")

    def test_a_byte_that_is_not_text_costs_one_line_not_the_file(self) -> None:
        """The valid records around an invalid byte are still read."""
        self.started(RUN, 300, 1.0, "p-1")
        self.append(b"\xff\xfe not text\n")
        self.started(RUN, 301, 2.0, "p-2")
        found = self.reader.logged(RUN)
        self.assertEqual(
            sorted(item.pid for item in found.processes), [300, 301], msg="both good lines"
        )
        self.assertIn("line 2", str(found.problem), msg="the damaged line is named")

    def test_a_rotated_file_is_read_too(self) -> None:
        """A long run's early records are in the file that was closed."""
        self.started(RUN, 300, 1.0, "p-1")
        path = self.folder / "runs" / RUN.value / "run.log"
        path.rename(path.with_name("run.1.log"))
        self.started(RUN, 301, 2.0, "p-2")
        self.assertEqual(
            sorted(item.pid for item in self.reader.logged(RUN).processes),
            [300, 301],
            msg="both files",
        )


if __name__ == "__main__":
    unittest.main()
