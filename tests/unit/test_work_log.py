"""Tests of the work log as the components use it: one call, one record, in the right files."""

import json
import os
import tempfile
import unittest
from datetime import UTC
from pathlib import Path

from agents_dispatcher.adapters.system.log_record import (
    RecordExec,
    RecordKind,
    RecordLevel,
    RecordResult,
)
from agents_dispatcher.adapters.system.work_log import (
    FailurePolicy,
    LogIdentity,
    RunNotes,
    WorkLog,
    current_identity,
)
from agents_dispatcher.application.errors import WorkLogError

NOW = 1796205005.25
IDENTITY = LogIdentity(process_name="agentsd", pid=4242, process_start=1796200000.5, caller=None)
ROTATE_BYTES = 1048576


class WorkLogTests(unittest.TestCase):
    """What one `write` puts on disk."""

    def setUp(self) -> None:
        """Make an empty place for the log folder."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name) / "logs"
        self.log = WorkLog(str(self.folder), UTC, ROTATE_BYTES, lambda: NOW, IDENTITY)

    def lines(self, path: Path) -> list[dict[str, object]]:
        """Return the records of one file."""
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_a_record_goes_to_the_daily_file_of_the_clock_with_the_identity_of_the_process(
        self,
    ) -> None:
        """The author is this process and the component that wrote."""
        self.log.write(RecordKind.ACTION, RecordLevel.INFO, "router", "route.decision")
        (record,) = self.lines(self.folder / "agentsd-2026-12-02.log")
        author = record["author"]
        self.assertEqual(record["action"], "route.decision", msg="the action")
        self.assertEqual(record["kind"], "action", msg="the kind")
        self.assertEqual(author["component"], "router", msg="the component")  # type: ignore[index]
        self.assertEqual(author["pid"], 4242, msg="the pid")  # type: ignore[index]
        self.assertEqual(author["process_name"], "agentsd", msg="the process name")  # type: ignore[index]
        self.assertEqual(author["process_start"], 1796200000.5, msg="the start")  # type: ignore[index]
        self.assertIsNone(author["run_id"], msg="no run")  # type: ignore[index]

    def test_a_record_of_a_run_goes_to_the_daily_file_and_to_the_file_of_the_run(self) -> None:
        """Both files hold the same line."""
        self.log.write(
            RecordKind.ACTION, RecordLevel.INFO, "supervisor", "note", run_id="run-1", data={"a": 1}
        )
        daily = (self.folder / "agentsd-2026-12-02.log").read_text(encoding="utf-8")
        per_run = (self.folder / "runs" / "run-1" / "run.log").read_text(encoding="utf-8")
        self.assertEqual(daily, per_run, msg="the same record in both")
        self.assertEqual(json.loads(daily)["author"]["run_id"], "run-1", msg="the run is named")

    def test_provider_model_and_data_are_carried(self) -> None:
        """Optional parts reach the record."""
        self.log.write(
            RecordKind.OBSERVATION,
            RecordLevel.WARNING,
            "reaper",
            "residual.held",
            provider="codex",
            model="m1",
            data={"name": "x"},
        )
        (record,) = self.lines(self.folder / "agentsd-2026-12-02.log")
        self.assertEqual(record["author"]["provider"], "codex", msg="provider")  # type: ignore[index]
        self.assertEqual(record["author"]["model"], "m1", msg="model")  # type: ignore[index]
        self.assertEqual(record["data"], {"name": "x"}, msg="data")
        self.assertEqual(record["level"], "warning", msg="level")

    def test_a_file_that_cannot_be_written_raises_a_work_log_error(self) -> None:
        """Never silent."""
        self.folder.mkdir(mode=0o700)
        (self.folder / "agentsd-2026-12-02.log").mkdir()
        with self.assertRaises(WorkLogError, msg="refused"):
            self.log.write(RecordKind.ACTION, RecordLevel.INFO, "router", "x")

    def test_a_note_of_a_run_is_a_record_of_its_supervisor_in_both_files(self) -> None:
        """The supervisor's text and its level, for the run."""
        notes = RunNotes(self.log, "run-9")
        notes.write("package: /somewhere")
        notes.write("the start time could not be read", RecordLevel.ERROR)
        first, second = self.lines(self.folder / "runs" / "run-9" / "run.log")
        self.assertEqual(first["action"], "supervisor.note", msg="the action")
        self.assertEqual(first["data"], {"text": "package: /somewhere"}, msg="the text")
        self.assertEqual(first["author"]["component"], "supervisor", msg="the component")  # type: ignore[index]
        self.assertEqual(second["level"], "error", msg="the level is kept")
        self.assertEqual(
            len(self.lines(self.folder / "agentsd-2026-12-02.log")), 2, msg="also in the daily file"
        )

    def test_a_value_that_is_not_json_is_a_work_log_error_and_writes_nothing(self) -> None:
        """NaN is not JSON and an object has no JSON form; neither reaches the file."""
        for bad in (float("nan"), float("inf"), object()):
            with self.subTest(value=repr(bad)), self.assertRaises(WorkLogError, msg="refused"):
                self.log.write(RecordKind.ACTION, RecordLevel.INFO, "x", "y", data={"v": bad})
        self.assertFalse(self.folder.exists(), msg="nothing was written")

    def test_a_run_id_that_is_refused_is_refused_before_the_daily_file_is_written(self) -> None:
        """No half-written record that a retry would duplicate."""
        with self.assertRaises(WorkLogError, msg="refused"):
            self.log.write(RecordKind.ACTION, RecordLevel.INFO, "x", "y", run_id="../escape")
        self.assertFalse(self.folder.exists(), msg="the daily file was not written first")

    def test_strings_in_the_data_are_redacted_at_every_depth(self) -> None:
        """A credential in a free-text field never reaches a file."""
        log = WorkLog(
            str(self.folder),
            UTC,
            ROTATE_BYTES,
            lambda: NOW,
            IDENTITY,
            redaction_patterns=(r"sk-[A-Za-z0-9]{10,}",),
        )
        log.write(
            RecordKind.ACTION,
            RecordLevel.INFO,
            "x",
            "y",
            data={"text": "key sk-ABCDEFGHIJKL1234", "list": ["a sk-ABCDEFGHIJKL1234"], "n": 1},
        )
        (record,) = self.lines(self.folder / "agentsd-2026-12-02.log")
        self.assertEqual(
            record["data"],
            {"text": "key [redacted]", "list": ["a [redacted]"], "n": 1},
            msg="redacted, other values kept",
        )

    def test_the_executed_part_and_the_result_are_written_and_the_argv_is_redacted(self) -> None:
        """A process record carries what ran and how it ended; a secret in argv is masked."""
        log = WorkLog(
            str(self.folder),
            UTC,
            ROTATE_BYTES,
            lambda: NOW,
            IDENTITY,
            redaction_patterns=(r"sk-[A-Za-z0-9]{10,}",),
        )
        log.write(
            RecordKind.PROCESS_START,
            RecordLevel.INFO,
            "git",
            "process.git",
            exec_part=RecordExec(("git", "--token=sk-ABCDEFGHIJKL1234"), "/work", ("HOME", "PATH")),
            result=RecordResult(0, None, 1.5, 3, "ab" * 32, "ok"),
        )
        (record,) = self.lines(self.folder / "agentsd-2026-12-02.log")
        self.assertEqual(
            record["exec"],
            {"argv": ["git", "--token=[redacted]"], "cwd": "/work", "env_names": ["HOME", "PATH"]},
            msg="what ran, with the secret masked",
        )
        self.assertEqual(record["result"]["exit_code"], 0, msg="the result is written")  # type: ignore[index]

    def test_a_record_that_may_not_be_held_is_an_error_under_buffered_active(self) -> None:
        """A process start is never held in the outbox: no record, no process."""
        scratch = Path(self.folder).parent
        log = WorkLog(
            str(scratch / "blocked"),
            UTC,
            ROTATE_BYTES,
            lambda: NOW,
            IDENTITY,
            policy=FailurePolicy(
                "buffered_active", 5.0, 1_000_000, 8, outbox_directory=str(scratch / "outbox")
            ),
        )
        (scratch / "blocked").write_text("a file where the folder should be", encoding="utf-8")
        with self.assertRaises(WorkLogError, msg="refused, not held"):
            log.write(
                RecordKind.PROCESS_START, RecordLevel.INFO, "x", "y", run_id="run-1", hold=False
            )
        self.assertFalse((scratch / "outbox").exists(), msg="nothing was held")

    def test_a_record_below_the_configured_level_is_not_written(self) -> None:
        """`logging.level` decides what is written."""
        log = WorkLog(str(self.folder), UTC, ROTATE_BYTES, lambda: NOW, IDENTITY, level="warning")
        log.write(RecordKind.ACTION, RecordLevel.INFO, "x", "quiet")
        log.write(RecordKind.ACTION, RecordLevel.WARNING, "x", "loud")
        log.write(RecordKind.ACTION, RecordLevel.ERROR, "x", "louder")
        records = self.lines(self.folder / "agentsd-2026-12-02.log")
        self.assertEqual([r["action"] for r in records], ["loud", "louder"], msg="warning and up")

    def test_the_current_identity_names_this_process(self) -> None:
        """Read from the process, with a caller when one is given."""
        identity = current_identity("mcp-client")
        self.assertEqual(identity.pid, os.getpid(), msg="this pid")
        self.assertEqual(identity.caller, "mcp-client", msg="the caller")
        self.assertTrue(identity.process_name, msg="a name")


if __name__ == "__main__":
    unittest.main()
