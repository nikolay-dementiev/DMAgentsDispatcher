"""What the wired services warn about, and what waits for a person, reach a real reply."""

import io
import json
import sqlite3
import sys
import time
import uuid
from contextlib import closing
from unittest.mock import patch

from agents_dispatcher.adapters.system.decision_log import FileQuarantineLog
from agents_dispatcher.adapters.system.signal_interrupts import SignalInterrupts
from agents_dispatcher.adapters.system.thread_warnings import ThreadWarnings
from agents_dispatcher.application.errors import DecisionLogError
from agents_dispatcher.application.ports import AcceptedRun, FinishRecord, ProcessIdentity
from agents_dispatcher.composition.cli import build_services
from agents_dispatcher.domain.run import Limits, RunId, RunState, TerminalReason
from agents_dispatcher.interfaces.cli.app import main
from tests.e2e import test_walking_skeleton as skeleton
from tests.e2e.test_background_runs import BackgroundCase
from tests.e2e.test_mcp_real_runs import RealServerCase
from tests.process.test_mcp_server_process import call
from tests.support.quiet import NoAttention
from tests.support.routing import ROUTING

GONE_GROUP = 999_999_999


def held_run(case: BackgroundCase, *, outcome: bool = True) -> RunId:
    """Put a run of the temporary account into quarantine, with no process left."""
    run_id = RunId(str(uuid.uuid4()))
    store = case.store()
    store.accept(AcceptedRun(run_id, str(case.repo), "t", Limits(60.0, 1 << 30), ROUTING))
    store.claim(run_id, ProcessIdentity(pgid=GONE_GROUP, start_time_s=None))
    store.set_state(run_id, RunState.FINALIZING)
    record = FinishRecord(TerminalReason.COMPLETED, None, 0, None, 0, 1.0, "{}")
    store.quarantine(run_id, record, [])
    if not outcome:
        path = f"{case.root}/state/runs.sqlite3"
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(
                "UPDATE runs SET pending_json = NULL WHERE run_id = ?", (run_id.value,)
            )
    return run_id


def stuck_orphan(case: BackgroundCase) -> None:
    """Put in the store a run whose supervisor is gone and whose record cannot be changed."""
    run_id = RunId(str(uuid.uuid4()))
    store = case.store()
    store.accept(AcceptedRun(run_id, str(case.repo), "t", Limits(60.0, 1 << 30), ROUTING))
    store.claim(run_id, ProcessIdentity(pgid=GONE_GROUP, start_time_s=time.time() - 3600))
    store.set_state(run_id, RunState.RUNNING)
    path = f"{case.root}/state/runs.sqlite3"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "CREATE TRIGGER stuck BEFORE UPDATE ON runs "
            f"WHEN old.run_id = '{run_id.value}' "
            "BEGIN SELECT RAISE(ABORT, 'no'); END"
        )


class McpWiringTests(RealServerCase):
    """The shipped server tells a call's warnings and what is held."""

    def test_a_tool_reply_carries_the_sweepers_warning_and_the_held_run(self) -> None:
        """Both come through the real composition root."""
        run_id = held_run(self)
        stuck_orphan(self)
        self.install("")
        server = self.serve()
        server.send(
            call(
                1,
                "route",
                {"repo": str(self.repo), "task": skeleton.TASK, "task_type": "implement"},
            )
        )
        result = server.receive()["result"]
        assert isinstance(result, dict)  # noqa: S101 - narrows the type
        reply = result["structuredContent"]
        codes = [warning["code"] for warning in reply["warnings"]]
        self.assertIn("SWEEP_PROBLEM", codes, msg="the sweeper's warning")
        items = [item["id"] for item in reply["attention"]]
        self.assertEqual(items, [f"quarantine:{run_id.value}"], msg="the held run")


class ServiceWiringTests(BackgroundCase):
    """The sweeper and the re-check warn into the same collector."""

    def command(self, *argv: str) -> list[str]:
        """Run a command with the wired services; return the codes of its warnings."""
        warnings = ThreadWarnings()
        stdout = io.StringIO()
        main(
            list(argv),
            stdout,
            io.StringIO(),
            skeleton.FixedVersion(),
            lambda: build_services(
                self.settings(),
                account_home=str(self.home),
                account_user="example",
                interpreter=sys.executable,
                path=f"{self.bin}:/usr/bin:/bin",
                user_settings=str(self.settings_file),
                warnings=warnings,
            ),
            SignalInterrupts(),
            warnings=warnings,
            attention=NoAttention(),
        )
        return [warning["code"] for warning in json.loads(stdout.getvalue())["warnings"]]

    def submit(self) -> list[str]:
        """Start a run, which sweeps and re-checks first, and wait for its supervisor."""
        self.install("")
        return self.command(
            "start", "--repo", str(self.repo), "--task", "t", "--task-type", "implement"
        )

    def test_the_sweepers_warning_is_in_the_reply(self) -> None:
        """A claimed run whose supervisor is gone cannot be closed."""
        stuck_orphan(self)
        self.assertIn("SWEEP_PROBLEM", self.submit(), msg="the sweeper's warning")

    def test_the_lost_log_line_of_a_recheck_is_in_the_reply(self) -> None:
        """A held run with no kept outcome cannot be looked at, and that cannot be logged."""
        held_run(self, outcome=False)
        lost = DecisionLogError("the disk is full")
        with patch.object(FileQuarantineLog, "record", side_effect=lost):
            codes = self.submit()
        self.assertIn("LOG_LINE_LOST", codes, msg="the re-check's warning")
