"""`gc --apply` as the program builds it: a real store, a real repository, a real folder."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from agents_dispatcher.adapters.system.git_workspace import GitWorkspace
from agents_dispatcher.application.ports import AcceptedRun, FinishRecord
from agents_dispatcher.composition.account_store import open_account_store
from agents_dispatcher.composition.cli import build_account_storage_removal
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

    def test_an_old_enough_folder_is_removed_from_a_real_account(self) -> None:
        """A shortened age of one second, shown by a later end of another run."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        settings = load_account_settings(str(root))
        self.assertTrue(Path(settings.run_area_path).is_relative_to(root), msg="scratch account")
        repo = make_repo(root / "repo")
        store = open_account_store(settings)
        routing = RunRouting("implement", TaskMode.WRITE, "anthropic", None, None, ())
        for run_id in (RUN_ID, LATER):
            store.accept(AcceptedRun(run_id, str(repo), "task", Limits(60.0, 1024), routing))
        GitWorkspace(settings.run_area_path, plain_starter()).prepare(repo, RUN_ID)
        store.finish(RUN_ID, RECORD)
        time.sleep(1.1)
        store.finish(LATER, RECORD)
        sandbox = Path(settings.run_area_path, RUN_ID.sandbox_name)
        with mock.patch(
            "agents_dispatcher.composition.cli.account_home_dir", return_value=str(root)
        ):
            report = build_account_storage_removal(1.0).apply()
        done = {item.kind: item.outcome for item in report.items if item.run_id == RUN_ID}
        self.assertEqual(done["folder"], "removed", msg=f"{report.items}")
        self.assertFalse(sandbox.exists(), msg="gone from disk")
        self.assertEqual(report.failed, (), msg="everything was read")


if __name__ == "__main__":
    unittest.main()
