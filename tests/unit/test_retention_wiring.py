"""Each retention setting reaches the age it names, and a pass reads the sightings once."""

import contextlib
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from agents_dispatcher.adapters.system.settings_loader import user_settings_path
from agents_dispatcher.application.ports import AcceptedRun, FinishRecord
from agents_dispatcher.application.storage_report import (
    FoundFile,
    FoundRun,
    Inventory,
    StoragePolicy,
    build_report,
)
from agents_dispatcher.composition import cli
from agents_dispatcher.composition.account_store import open_account_store
from agents_dispatcher.composition.retention import log_expiry, storage_policy
from agents_dispatcher.composition.wiring import (
    STORE_FILE,
    load_account_settings,
)
from agents_dispatcher.domain import retention
from agents_dispatcher.domain.retention import Ages, FileState, RunFacts, Sighting
from agents_dispatcher.domain.routing import RunRouting, TaskMode
from agents_dispatcher.domain.run import Limits, RunId, RunState, TerminalReason

ONLY = RunId("3f2b8c1e-5d4a-4b7e-9c3a-1f2e3d4c5b6a")
MERGED = RunId("9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d")
# Five values no two of which are alike, in millions of seconds.
FIVE = """
[retention]
text_s = "1000000"
diagnostics_s = "2000000"
sandbox_s = "3000000"
log_s = "4000000"
rescue_s = "5000000"
"""


class Silent:
    """A record writer nobody reads."""

    def write(self, *_: object, **__: object) -> None:
        """Keep nothing."""


class FiveValuesCase(unittest.TestCase):
    """A temporary home whose user file sets five different times."""

    def setUp(self) -> None:
        """Write the user file and load it."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = directory.name
        path = Path(user_settings_path(self.home))
        path.parent.mkdir(parents=True)
        path.write_text(FIVE, encoding="utf-8")
        self.settings = load_account_settings(self.home)


class ReaderWiringTests(FiveValuesCase):
    """Through the reader of `storage` and `gc`."""

    def ended_run(self, run_id: RunId, branch: str | None) -> None:
        """Record an ended write run with a folder that holds diagnostics and work."""
        store = open_account_store(self.settings)
        routing = RunRouting("implement", TaskMode.WRITE, "anthropic", None, None, ())
        store.accept(AcceptedRun(run_id, "/work/repo", "task", Limits(60.0, 1024), routing))
        store.finish(
            run_id, FinishRecord(TerminalReason.COMPLETED, branch, 1, None, 0, 1.0, "report")
        )
        folder = Path(self.settings.run_area_path) / run_id.sandbox_name
        for name in ("logs/out.txt", "worktree/file"):
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text("x", encoding="utf-8")

    def test_the_inspector_scratch_waits_the_time_of_a_run_folder(self) -> None:
        """Not that of the text or of the diagnostics."""
        policy = storage_policy(self.settings)
        self.assertEqual(policy.scratch_s, self.settings.retention_sandbox_s, msg="folder time")
        self.assertNotIn(
            policy.scratch_s, (policy.ages.text_s, policy.ages.diagnostics_s), msg="told apart"
        )

    def test_every_item_waits_the_time_of_its_own_setting(self) -> None:
        """What is missing for each is the whole of its own setting."""
        self.ended_run(ONLY, None)
        self.ended_run(MERGED, "agentsd-result")
        log = Path(self.settings.logging_directory) / "agentsd-2000-01-01.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("record\n", encoding="utf-8")
        with mock.patch.object(cli, "account_home_dir", return_value=self.home):
            report = cli.build_account_storage_reading().report()
        now = time.time()
        waits = {
            (item.run_id, item.kind): round(((item.not_before or now) - now) / 1e6)
            for item in report.items
        }
        self.assertEqual(
            waits,
            {
                (ONLY, "task and report"): 0,  # an only copy keeps its text
                (ONLY, "diagnostics"): 2,
                (ONLY, "folder"): 5,
                (MERGED, "task and report"): 1,
                (MERGED, "diagnostics"): 2,
                (MERGED, "folder"): 3,
                (None, "log"): 4,
            },
            msg="each age from its own setting",
        )


class PassWiringTests(FiveValuesCase):
    """Through the pass that removes log files."""

    def removable_after(self, seen_s: float) -> bool:
        """Say whether an old log file may go when the account was then seen for `seen_s`."""
        state = FileState("agentsd-2000-01-01.log", 1, 1, 946_684_800 * 10**9)
        expiry = log_expiry(self.settings, Silent())
        expiry((state,))
        database = sqlite3.connect(Path(self.settings.store_path) / STORE_FILE)
        with contextlib.closing(database) as connection, connection:
            connection.executemany(
                "INSERT INTO account_seen (wall_s, boot_id, continuous_s) VALUES (?, 'b', ?)",
                [(time.time(), 0.0), (time.time(), seen_s)],
            )
        return expiry((state,))(state)

    def test_a_log_stays_until_the_log_time_and_no_longer(self) -> None:
        """Between the settings around it, only the log time gives both answers."""
        self.assertFalse(self.removable_after(3_500_000.0), msg="not yet at three and a half")
        self.assertTrue(self.removable_after(1_000_000.0), msg="gone at four and a half")


class WorkTests(FiveValuesCase):
    """The table of sightings is summed once, however many items are judged."""

    ROWS = 200

    def counted(self) -> mock.MagicMock:
        """Count the calls of the gap between two rows."""
        patcher = mock.patch.object(retention, "gap_s", wraps=retention.gap_s)
        counter = patcher.start()
        self.addCleanup(patcher.stop)
        return counter

    def test_a_report_sums_the_rows_once(self) -> None:
        """Fifty runs and fifty files over two hundred rows."""
        seen = tuple(Sighting(float(n), "b", float(n), n) for n in range(1, self.ROWS + 1))
        facts = RunFacts(
            RunState.TERMINAL, TaskMode.READ, 1.0, None, None, None, None, folder_present=False
        )
        runs = tuple(FoundRun(ONLY, facts, 10, None, 0, None) for _ in range(50))
        files = tuple(FoundFile(f"f{n}", 1, 1.0, first_seen=n) for n in range(50))
        counter = self.counted()
        policy = StoragePolicy(Ages(1.0, 1.0, 1.0, 1.0), log_s=1.0, scratch_s=1.0)
        report = build_report(Inventory(runs, files, (), seen, 0, ()), policy, 1e9)
        self.assertEqual(len(report.items), 100, msg="all judged")
        self.assertEqual(counter.call_count, self.ROWS - 1, msg="one walk of the table")

    def test_a_pass_sums_the_rows_once(self) -> None:
        """Fifty files over two hundred rows."""
        states = tuple(
            FileState(f"f{n}", n, 1, Path(self.home).stat().st_mtime_ns) for n in range(50)
        )
        open_account_store(self.settings).note_seen()
        expiry = log_expiry(self.settings, Silent())
        expiry(states)  # the files are first seen at the one row there is
        database = sqlite3.connect(Path(self.settings.store_path) / STORE_FILE)
        with contextlib.closing(database) as connection, connection:
            connection.executemany(
                "INSERT INTO account_seen (wall_s, boot_id, continuous_s) VALUES (1, 'b', ?)",
                [(float(n),) for n in range(self.ROWS - 1)],
            )
        counter = self.counted()
        expired = expiry(states)
        for state in states:
            expired(state)
        self.assertEqual(counter.call_count, self.ROWS - 1, msg="one walk of the table")


if __name__ == "__main__":
    unittest.main()
