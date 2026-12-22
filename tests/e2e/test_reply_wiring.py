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
from agents_dispatcher.composition import cli as composition
from agents_dispatcher.composition.cli import build_services
from agents_dispatcher.composition.wiring import load_account_settings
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


class AccountAttentionWiringTests(BackgroundCase):
    """The reader the console script builds takes both of its settings from the account."""

    def setUp(self) -> None:
        """Keep the user settings where the composition root reads them."""
        super().setUp()
        self.settings_file = self.home / ".config" / "agents-dispatcher" / "settings.toml"
        self.settings_file.parent.mkdir(parents=True)
        self.extra_settings = '[public]\nattention_max_items = 1\nattention_busy_s = "0.1"\n'
        self.settings()
        home = patch.object(composition, "account_home_dir", lambda: str(self.home))
        home.start()
        self.addCleanup(home.stop)

    def test_the_limit_and_the_short_wait_come_from_their_keys(self) -> None:
        """One item of two is listed, and a held store is given up on quickly."""
        held_run(self)
        held_run(self)
        items, notices = composition.build_account_attention().read()
        self.assertEqual(len(items or ()), 1, msg="attention_max_items")
        self.assertEqual([n.code for n in notices], ["ATTENTION_TRUNCATED"], msg="the total")
        path = f"{self.root}/state/runs.sqlite3"
        with closing(sqlite3.connect(path, isolation_level=None)) as writer:
            writer.execute("BEGIN EXCLUSIVE")
            began = time.monotonic()
            items, _ = composition.build_account_attention().read()
            waited = time.monotonic() - began
            writer.execute("ROLLBACK")
        self.assertIsNone(items, msg="not read")
        self.assertLess(waited, 1.5, msg="attention_busy_s, not the store's own 2 s")

    def test_a_reader_over_loaded_settings_keeps_their_store(self) -> None:
        """A settings file edited later does not move what a running server is asked about."""
        held_run(self)
        reader = composition.attention_over(load_account_settings(str(self.home)))
        self.settings_file.write_text('[store]\npath = "/nowhere/else"\n', encoding="utf-8")
        items, _ = reader.read()
        self.assertEqual(len(items or ()), 1, msg="the held run of the server's store")

    def test_a_run_that_a_command_takes_out_of_quarantine_is_no_longer_listed(self) -> None:
        """The list is read after the operation."""
        run_id = held_run(self)
        warnings = ThreadWarnings()
        stdout = io.StringIO()
        main(
            ["quarantine", "resolve", run_id.value, "--release", "--confirm", run_id.value],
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
            attention=composition.build_account_attention(),
        )
        reply = json.loads(stdout.getvalue())
        self.assertEqual(reply["result"].get("success", {}).get("outcome"), "RELEASED", msg=reply)
        self.assertEqual(reply["attention"], [], msg="nothing waits any more")
