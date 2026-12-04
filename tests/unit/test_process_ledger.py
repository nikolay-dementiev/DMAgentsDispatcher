"""Tests of the process ledger: what each process record holds and what it never holds."""

import json
import tempfile
import unittest
from datetime import UTC
from pathlib import Path
from typing import Any

from agents_dispatcher.adapters.system.log_excerpt import digest_of
from agents_dispatcher.adapters.system.process_ledger import WorkLogProcessLedger
from agents_dispatcher.adapters.system.work_log import FailurePolicy, LogIdentity, WorkLog
from agents_dispatcher.application.errors import WorkLogError
from agents_dispatcher.application.ports import ProcessSpec

NOW = 1796205005.25
IDENTITY = LogIdentity(process_name="agentsd", pid=4242, process_start=1796200000.5, caller=None)
PROCESS_ID = "6d1c0e5a-0000-4000-8000-000000000001"
DAILY = "agentsd-2026-12-02.log"


class ProcessLedgerTests(unittest.TestCase):
    """One record per event, with the argument vector bounded and redacted."""

    def setUp(self) -> None:
        """Make a log in a temporary folder and a ledger over it."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name) / "logs"
        log = WorkLog(
            str(self.folder),
            UTC,
            1048576,
            lambda: NOW,
            IDENTITY,
            redaction_patterns=(r"sk-[A-Za-z0-9]{10,}",),
        )
        self.ledger = WorkLogProcessLedger(
            log,
            argv_element_bytes=16,
            excerpt_bytes=12,
            redaction_patterns=(r"sk-[A-Za-z0-9]{10,}",),
        )

    def records(self) -> list[dict[str, Any]]:
        """Return every record of the daily file."""
        path = self.folder / DAILY
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_the_start_record_names_what_will_run_with_environment_names_only(self) -> None:
        """No value of the environment is written; the argument vector is redacted."""
        spec = ProcessSpec("git", ("git", "--tok=sk-ABCDEFGHIJKL1234"), cwd="/work")
        self.ledger.starting(spec, PROCESS_ID, ("PATH", "HOME"))
        (record,) = self.records()
        self.assertEqual(record["kind"], "process_start", msg="the kind")
        self.assertEqual(record["action"], "process.start", msg="the action")
        self.assertEqual(record["author"]["component"], "git", msg="the component")
        self.assertEqual(
            record["exec"],
            {"argv": ["git", "--tok=[redacted]"], "cwd": "/work", "env_names": ["PATH", "HOME"]},
            msg="what will run, names only",
        )
        self.assertEqual(record["data"], {"process_id": PROCESS_ID}, msg="the id of the process")

    def test_the_value_after_a_flag_that_names_a_secret_is_redacted(self) -> None:
        """`--token abc` splits the secret from its name; the name still says what follows."""
        spec = ProcessSpec(
            "tool", ("tool", "--token", "abc123", "--api-key", "k", "--name", "plain", "-p", "x")
        )
        self.ledger.starting(spec, PROCESS_ID, ())
        (record,) = self.records()
        self.assertEqual(
            record["exec"]["argv"],
            [
                "tool",
                "--token",
                "[redacted]",
                "--api-key",
                "[redacted]",
                "--name",
                "plain",
                "-p",
                "x",
            ],
            msg="only the values of secret-named flags are masked",
        )

    def test_only_the_profile_of_a_sandbox_command_is_replaced_not_every_value_after_p(
        self,
    ) -> None:
        """A worker's own `-p <prompt>` flag is not the profile and keeps its fidelity."""
        spec = ProcessSpec(
            "worker", ("/usr/bin/sandbox-exec", "-p", "(version 1)", "claude", "-p", "go")
        )
        self.ledger.starting(spec, PROCESS_ID, ())
        (record,) = self.records()
        argv = record["exec"]["argv"]
        self.assertTrue(argv[2].startswith("<sandbox profile "), msg="the profile is a placeholder")
        self.assertEqual(argv[-2:], ["-p", "go"], msg="the worker's own flag value is kept")

    def test_a_long_argument_is_cut_and_its_size_is_noted(self) -> None:
        """One argument never fills the log."""
        spec = ProcessSpec("git", ("git", "x" * 40))
        self.ledger.starting(spec, PROCESS_ID, ())
        (record,) = self.records()
        argv = record["exec"]["argv"]
        self.assertEqual(argv[1], "x" * 16 + "...[40 bytes]", msg="cut at the bound, size noted")

    def test_a_sandbox_profile_is_replaced_by_its_size_and_hash(self) -> None:
        """The text after `-p` of a sandbox command is a placeholder."""
        profile = "(version 1)(deny default)"
        spec = ProcessSpec("confinement", ("/usr/bin/sandbox-exec", "-p", profile, "shim"))
        self.ledger.starting(spec, PROCESS_ID, ())
        (record,) = self.records()
        argv = record["exec"]["argv"]
        self.assertEqual(argv[1], "-p", msg="the flag stays")
        self.assertRegex(
            argv[2],
            rf"^<sandbox profile {len(profile)} bytes sha256 [0-9a-f]{{64}}>$",
            msg="placeholder",
        )

    def test_the_started_record_carries_the_pid_and_the_start_time_of_the_child(self) -> None:
        """What a later cleanup needs to recognise the process."""
        spec = ProcessSpec("git", ("git", "status"), run_id="run-1")
        self.ledger.started(spec, PROCESS_ID, 777, 1796205000.5)
        (record,) = self.records()
        self.assertEqual(record["action"], "process.started", msg="the action")
        self.assertEqual(
            record["data"],
            {"process_id": PROCESS_ID, "pid": 777, "process_start": 1796205000.5},
            msg="the identity of the child",
        )

    def test_the_end_record_has_the_result_with_size_hash_and_a_bounded_redacted_excerpt(
        self,
    ) -> None:
        """The whole output by size and hash, a part of it in clear."""
        spec = ProcessSpec("git", ("git", "status"))
        self.ledger.ended(
            spec,
            PROCESS_ID,
            returncode=3,
            signal=None,
            duration_s=1.5,
            output=digest_of(b"key sk-ABCDEFGHIJKL1234 and more text"),
        )
        (record,) = self.records()
        result = record["result"]
        self.assertEqual(record["kind"], "process_end", msg="the kind")
        self.assertEqual(result["exit_code"], 3, msg="the exit code")
        self.assertEqual(result["duration_s"], 1.5, msg="the duration")
        self.assertEqual(result["output_bytes"], 37, msg="the whole size")
        self.assertEqual(len(result["excerpt"].encode()), 12, msg="cut to the bound")
        self.assertNotIn("sk-", result["excerpt"], msg="redacted before the cut")

    def test_a_look_at_the_process_table_is_one_record_of_the_ps_it_ran(self) -> None:
        """The pid, status and duration the shim reported, with the id of the shim."""
        spec = ProcessSpec("confinement", ("python", "shim.py"), run_id="run-1")
        self.ledger.table_look(spec, PROCESS_ID, ps_pid=555, returncode=0, duration_s=0.012)
        (record,) = self.records()
        self.assertEqual(record["kind"], "process_end", msg="the kind")
        self.assertEqual(record["action"], "process.shim_ps", msg="the action")
        self.assertEqual(
            record["exec"]["argv"], ["/bin/ps", "-ax", "-o", "pid=,pgid="], msg="what ran"
        )
        self.assertEqual(record["result"]["duration_s"], 0.012, msg="the duration")
        self.assertEqual(
            record["data"],
            {"process_id": PROCESS_ID, "pid": 555, "reported_after_the_fact": True},
            msg="whose look it was and that the write came after it",
        )

    def test_a_start_record_that_cannot_be_written_is_a_work_log_error(self) -> None:
        """No record, no process: the starter relies on this being raised."""
        self.folder.parent.mkdir(exist_ok=True)
        self.folder.write_text("a file where the folder should be", encoding="utf-8")
        with self.assertRaises(WorkLogError, msg="refused"):
            self.ledger.starting(ProcessSpec("git", ("git",)), PROCESS_ID, ())

    def test_the_identity_record_is_never_held_in_an_outbox_that_a_cleanup_cannot_read(
        self,
    ) -> None:
        """The pid and start time are what a cleanup matches: held in an outbox, they are lost."""
        scratch = self.folder.parent
        blocked = scratch / "blocked"
        blocked.write_text("a file where the folder should be", encoding="utf-8")
        log = WorkLog(
            str(blocked),
            UTC,
            1048576,
            lambda: NOW,
            IDENTITY,
            policy=FailurePolicy(
                "buffered_active", 5.0, 1_000_000, 8, outbox_directory=str(scratch / "outbox")
            ),
        )
        ledger = WorkLogProcessLedger(
            log, argv_element_bytes=16, excerpt_bytes=12, redaction_patterns=()
        )
        spec = ProcessSpec("git", ("git",), run_id="run-1")
        with self.assertRaises(WorkLogError, msg="refused, not held"):
            ledger.started(spec, PROCESS_ID, 555, 1796205000.5)
        self.assertFalse((scratch / "outbox").exists(), msg="nothing was held")


if __name__ == "__main__":
    unittest.main()
