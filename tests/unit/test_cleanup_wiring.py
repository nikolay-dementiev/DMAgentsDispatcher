"""`gc --apply` as the program builds it: a real store, a real repository, a real folder."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from agents_dispatcher.adapters.system.git_workspace import GitWorkspace
from agents_dispatcher.application.ports import AcceptedRun, FinishRecord
from agents_dispatcher.application.storage_report import StorageReport
from agents_dispatcher.composition.account_store import open_account_store
from agents_dispatcher.composition.cli import build_account_storage_removal
from agents_dispatcher.composition.supervisor import build_owners
from agents_dispatcher.composition.wiring import load_account_settings
from agents_dispatcher.domain.routing import RunRouting, TaskMode
from agents_dispatcher.domain.run import Limits, RunId, TerminalReason
from tests.support.git_repo import make_repo
from tests.support.process_kit import plain_starter
from tests.support.run_spies import RUN_ID

LATER = RunId("9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d")
RECORD = FinishRecord(TerminalReason.COMPLETED, "agentsd/result", 1, None, 0, 1.0, "report")


class WiringTests(unittest.TestCase):
    """The composition root hands over every part."""

    def setUp(self) -> None:
        """One ended run with its folder, seen as ended for more than a second."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.settings = load_account_settings(str(self.root))
        self.assertTrue(
            Path(self.settings.run_area_path).is_relative_to(self.root), msg="scratch account"
        )
        repo = make_repo(self.root / "repo")
        store = open_account_store(self.settings)
        routing = RunRouting("implement", TaskMode.WRITE, "anthropic", None, None, ())
        for run_id in (RUN_ID, LATER):
            store.accept(AcceptedRun(run_id, str(repo), "task", Limits(60.0, 1024), routing))
        GitWorkspace(self.settings.run_area_path, plain_starter()).prepare(repo, RUN_ID)
        store.finish(RUN_ID, RECORD)
        time.sleep(1.1)
        store.finish(LATER, RECORD)
        self.sandbox = Path(self.settings.run_area_path, RUN_ID.sandbox_name)
        # The owner locks exactly as a supervisor takes them.
        self.owners = build_owners(self.settings.store_path, self.fail)

    def apply(self) -> StorageReport:
        """Run `gc --apply` with a shortened age of one second."""
        with mock.patch(
            "agents_dispatcher.composition.cli.account_home_dir", return_value=str(self.root)
        ):
            return build_account_storage_removal(1.0).apply()

    def done(self, report: StorageReport, run_id: RunId) -> dict[str, tuple[str | None, str]]:
        """Return what was done to each kind of the run, and why."""
        return {
            item.kind: (item.outcome, item.because.value)
            for item in report.items
            if item.run_id == run_id
        }

    def test_an_old_enough_folder_is_removed_from_a_real_account(self) -> None:
        """With its lock file."""
        self.owners.hold(RUN_ID).release()
        report = self.apply()
        self.assertEqual(self.done(report, RUN_ID)["folder"][0], "removed", msg=f"{report.items}")
        self.assertFalse(self.sandbox.exists(), msg="gone from disk")
        self.assertEqual(report.failed, (), msg="everything was read")

    def test_a_run_its_supervisor_still_holds_is_left(self) -> None:
        """The command asks the same locks."""
        ownership = self.owners.hold(RUN_ID)
        self.addCleanup(ownership.release)
        report = self.apply()
        self.assertEqual(self.done(report, RUN_ID)["folder"], (None, "in_use"), msg="held")
        self.assertTrue(self.sandbox.exists(), msg="folder")

    def test_a_lock_without_a_folder_is_found_and_removed(self) -> None:
        """The command looks for it."""
        self.owners.hold(LATER).release()
        time.sleep(1.1)
        open_account_store(self.settings).note_seen()
        report = self.apply()
        self.assertEqual(self.done(report, LATER)["leftovers"][0], "removed", msg=f"{report.items}")


if __name__ == "__main__":
    unittest.main()
