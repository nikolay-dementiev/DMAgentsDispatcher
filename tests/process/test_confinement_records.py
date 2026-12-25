"""Tests of the work-log records of a confined run: the worker, the shim and the shim's looks."""

import json
import sys
import tempfile
import textwrap
import uuid
from datetime import UTC
from pathlib import Path
from typing import Any
from unittest import mock

from agents_dispatcher.adapters.system import launcher_shim
from agents_dispatcher.adapters.system.process_ledger import WorkLogProcessLedger
from agents_dispatcher.adapters.system.process_table import LibprocProcessTable
from agents_dispatcher.adapters.system.seatbelt_confinement import SeatbeltConfinement
from agents_dispatcher.adapters.system.seatbelt_profile import CLAUDE_CODE, ProviderProfile
from agents_dispatcher.adapters.system.subprocess_starter import SubprocessStarter
from agents_dispatcher.adapters.system.work_log import LogIdentity, WorkLog
from agents_dispatcher.application.errors import WorkLogError
from tests.process.test_launcher_shim_stop import PS_SOURCE
from tests.process.test_seatbelt_confinement import ConfinementCase
from tests.support.confinement_kit import real_confinement
from tests.support.fake_executable import FakeExecutable
from tests.support.start_times import start_time_of

NOW = 1796205005.25
IDENTITY = LogIdentity(process_name="agentsd", pid=4242, process_start=1796200000.5, caller=None)
DAILY = "agentsd-2026-12-02.log"
REPORT = """
    import os, pathlib, sys
    print(os.getpid(), os.environ["AGENTSD_PROCESS_ID"], os.environ["AGENTSD_RUN_ID"])
    """


class ConfinementRecordsTests(ConfinementCase):
    """What the log says about the processes of one confined run."""

    def setUp(self) -> None:
        """Wire the starter and the ledger over a work log in a temporary folder."""
        super().setUp()
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.logs = Path(scratch.name) / "logs"
        self.term_grace_s = 0.5
        self.use_log(self.logs)

    def use_log(self, folder: Path) -> None:
        """Write the records of this test to `folder`."""
        log = WorkLog(str(folder), UTC, 1048576, lambda: NOW, IDENTITY)
        self.ledger = WorkLogProcessLedger(
            log, argv_element_bytes=64, excerpt_bytes=64, redaction_patterns=()
        )
        table = LibprocProcessTable()
        self.starter = SubprocessStarter(
            self.ledger,
            new_process_id=lambda: str(uuid.uuid4()),
            start_time_of=lambda pid: start_time_of(table, pid),
            monotonic=lambda: NOW,
        )

    def confinement(
        self, *, denied: tuple[str, ...] = (), provider: ProviderProfile = CLAUDE_CODE
    ) -> SeatbeltConfinement:
        """Build the confinement over the recording starter and ledger."""
        return real_confinement(
            interpreter=sys.executable,
            provider=provider,
            term_grace_s=self.term_grace_s,
            kill_wait_s=1.0,
            denied=denied,
            table=self.table,
            knobs=self.knobs,
            starter=self.starter,
            ledger=self.ledger,
        )

    def records(self) -> list[dict[str, Any]]:
        """Return every record of the daily file."""
        path = self.logs / DAILY
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_the_worker_has_a_start_a_started_and_an_end_record_that_agree_with_what_ran(
        self,
    ) -> None:
        """The pid and the process id in the log are the worker's own."""
        outcome = self.execute(textwrap.dedent(REPORT))
        pid, process_id, marker = outcome.stdout.split()
        workers = [r for r in self.records() if r["author"]["component"] == "worker"]
        start, started, end = workers
        self.assertEqual(
            [r["action"] for r in workers],
            ["process.start", "process.started", "process.end"],
            msg="the three records of the worker",
        )
        self.assertEqual(start["data"]["process_id"], process_id, msg="the id the worker saw")
        self.assertEqual(started["data"]["pid"], int(pid), msg="the pid of the worker")
        self.assertEqual(end["result"]["exit_code"], 0, msg="its exit status")
        self.assertEqual(
            end["result"]["output_bytes"], len(outcome.stdout), msg="the size of what it wrote"
        )
        self.assertEqual(start["author"]["run_id"], marker, msg="the run")
        self.assertEqual(start["exec"]["argv"][:2], ["/usr/bin/sandbox-exec", "-p"], msg="argv")
        self.assertTrue(start["exec"]["argv"][2].startswith("<sandbox profile "), msg="profile")

    def test_the_worker_is_recorded_before_the_shim_that_starts_it_exists(self) -> None:
        """No record, no process: the worker's intent is on disk first."""
        self.execute(textwrap.dedent(REPORT))
        actions = [(r["author"]["component"], r["action"]) for r in self.records()]
        self.assertLess(
            actions.index(("worker", "process.start")),
            actions.index(("confinement", "process.start")),
            msg="worker intent before the shim start",
        )

    def test_the_shim_has_its_own_records_and_each_look_at_the_table_is_one_record(self) -> None:
        """Start, started, end of the shim and the `ps` runs it reported."""
        self.execute(textwrap.dedent(REPORT))
        shim = [r for r in self.records() if r["author"]["component"] == "confinement"]
        actions = [r["action"] for r in shim]
        self.assertEqual(actions[:2], ["process.start", "process.started"], msg="the shim starts")
        self.assertIn("process.shim_ps", actions, msg="the stop looked at the table")
        self.assertEqual(actions[-1], "process.end", msg="the shim end closes its records")

    def test_every_look_of_a_longer_stop_is_recorded_before_the_end_of_the_shim(self) -> None:
        """A process that ignores TERM makes the shim look again and again; no look is lost.

        The `ps` of this test answers at once and names a member of the group, so the number of
        looks does not depend on how fast the real one is on a loaded machine.
        """
        self.term_grace_s = 3.0
        fake = FakeExecutable("ps", 'echo "1 $PPID"\n', PS_SOURCE)  # the shim leads its group
        fake_ps = fake.write_to(self.outside)
        source = Path(launcher_shim.__file__).read_text(encoding="utf-8")
        self.assertIn('PS = "/bin/ps"', source, msg="the line to replace is in the shim")
        shim_copy = self.outside / "shim.py"
        shim_copy.write_text(
            source.replace('PS = "/bin/ps"', f"PS = {str(fake_ps)!r}"), encoding="utf-8"
        )
        patched = mock.patch.object(launcher_shim, "__file__", str(shim_copy))
        patched.start()
        self.addCleanup(patched.stop)
        self.execute(
            """
            import subprocess, sys
            stubborn = (
                "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                "print('up', flush=True); time.sleep(60)"
            )
            child = subprocess.Popen([sys.executable, "-c", stubborn], stdout=subprocess.PIPE)
            child.stdout.readline()
            """
        )
        shim = [r["action"] for r in self.records() if r["author"]["component"] == "confinement"]
        self.assertGreater(shim.count("process.shim_ps"), 1, msg="more than one look")
        self.assertEqual(shim[-1], "process.end", msg="and all of them before the end")

    def test_a_worker_start_record_that_cannot_be_written_starts_nothing(self) -> None:
        """The brief is never run when the log refuses its first record."""
        blocked = self.logs.parent / "blocked"
        blocked.write_text("a file where the log folder should be", encoding="utf-8")
        self.use_log(blocked)
        marker = self.outside / "ran.txt"
        with self.assertRaises(WorkLogError, msg="refused"):
            self.execute(f"import pathlib; pathlib.Path({str(marker)!r}).write_text('x')")
        self.assertFalse(marker.exists(), msg="the worker never ran")

    def test_a_shim_end_record_that_cannot_be_written_never_stops_the_cleanup(self) -> None:
        """The log died while the run was ending: the run is still cleaned up, the fault noted."""
        real = self.ledger

        class ShimEndFails:
            """Delegates to the real ledger, except that the shim's end cannot be written."""

            def __getattr__(self, name: str) -> Any:  # noqa: ANN401 - delegates every method
                return getattr(real, name)

            def ended(self, spec: Any, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
                if spec.component == "confinement":
                    message = "the log is full"
                    raise WorkLogError(message)
                real.ended(spec, *args, **kwargs)

        table = LibprocProcessTable()
        self.starter = SubprocessStarter(
            ShimEndFails(),
            new_process_id=lambda: str(uuid.uuid4()),
            start_time_of=lambda pid: start_time_of(table, pid),
            monotonic=lambda: NOW,
        )
        outcome = self.execute('print("done")')
        self.assertEqual(outcome.exit_status, 0, msg="the run went to its end")
        note = (self.sandbox / "logs" / "supervisor.txt").read_text(encoding="utf-8")
        self.assertIn("the log is full", note, msg="the fault is in the supervisor notes")


class OutputSinkTests(ConfinementCase):
    """The output of the worker reaches the sink while the worker still runs."""

    def test_the_sink_gets_the_output_as_it_grows_and_all_of_it_by_the_end(self) -> None:
        """The worker ends only once the sink has its first line; nothing is lost or doubled."""
        delivered: list[str] = []
        seen = self.sandbox / "first-line-seen"

        def sink(text: str) -> None:
            delivered.append(text)
            if "first" in "".join(delivered):
                seen.touch()

        outcome = self.execute(
            f"""
            import pathlib, sys, time
            print("first", flush=True)
            deadline = time.monotonic() + 30
            while not pathlib.Path({str(seen)!r}).exists():
                if time.monotonic() > deadline:
                    sys.exit(3)
                time.sleep(0.05)
            print("second", flush=True)
            """,
            sink=sink,
        )
        self.assertEqual("".join(delivered), outcome.stdout, msg="the same text, once")
        self.assertEqual(outcome.exit_status, 0, msg="the first line came while the worker ran")
        self.assertEqual(outcome.stdout, "first\nsecond\n", msg="and both lines are there")

    def test_a_sink_that_cannot_write_is_noted_and_the_run_goes_on(self) -> None:
        """A log fault after the start never ends the worker; it is said in the supervisor notes."""

        def broken(_text: str) -> None:
            message = "the log is full"
            raise WorkLogError(message)

        outcome = self.execute('print("hello")', sink=broken)
        self.assertEqual(outcome.exit_status, 0, msg="the worker ended by itself")
        note = (self.sandbox / "logs" / "supervisor.txt").read_text(encoding="utf-8")
        self.assertIn("the log is full", note, msg="the fault is in the supervisor notes")

    def test_a_notes_file_that_cannot_be_written_never_stops_the_cleanup(self) -> None:
        """A notes file that cannot be written is the log's own fault: the cleanup still runs."""

        def broken(_text: str) -> None:
            message = "the log is full"
            raise WorkLogError(message)

        (self.sandbox / "logs" / "supervisor.txt").mkdir(parents=True)
        outcome = self.execute('print("hello")', sink=broken)
        self.assertEqual(outcome.exit_status, 0, msg="the worker ended by itself")
