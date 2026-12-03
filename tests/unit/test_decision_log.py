"""Tests of the decision and inspection records: one record per decision, before anything exists."""

import stat
import tempfile
import unittest
from pathlib import Path

from agents_dispatcher.adapters.system.decision_log import FileDecisionLog, FileInspectionLog
from agents_dispatcher.application.errors import DecisionLogError
from agents_dispatcher.domain.routing import Recommendation, Rejected, RouteMode, TaskMode
from tests.support.routing import REFUSED, STARTED, TASK
from tests.support.work_log import make_work_log, read_records


class DecisionLogTests(unittest.TestCase):
    """What the record holds and who may read the file."""

    def setUp(self) -> None:
        """Create a private place for the log folder."""
        self._root = tempfile.TemporaryDirectory()
        self.addCleanup(self._root.cleanup)
        self.folder = Path(self._root.name) / "logs"
        self.log = FileDecisionLog(make_work_log(self.folder))

    def test_a_started_decision_is_one_record_with_every_evaluated_link(self) -> None:
        """Kind, task type, mode, request mode, and each link with its disposition and codes."""
        self.log.record(TASK, STARTED, RouteMode.ROUTE)
        (record,) = read_records(self.folder)
        self.assertEqual(record["action"], "route.decision", msg="the action")
        self.assertEqual(record["author"]["component"], "router", msg="the component")  # type: ignore[index]
        self.assertEqual(
            record["data"],
            {
                "decision": "STARTED",
                "task_type": "implement",
                "mode": "write",
                "request": "ROUTE",
                "links": [
                    {
                        "provider": "openai",
                        "disposition": "REFUSED",
                        "codes": ["PROVIDER_NOT_LOADED"],
                    },
                    {"provider": "anthropic", "disposition": "SELECTED", "codes": []},
                ],
            },
            msg="the decision with every link",
        )

    def test_a_recommendation_and_a_rejection_are_named_as_such(self) -> None:
        """One record each, in order; no task type is null."""
        no_type = TASK.__class__(None, TaskMode.READ, TASK.chain)
        self.log.record(
            no_type,
            Recommendation((REFUSED,), model="m", effort="e", mode=TaskMode.READ, task_type=None),
            RouteMode.START,
        )
        self.log.record(no_type, Rejected((REFUSED,), task_type=None), RouteMode.ROUTE)
        first, second = read_records(self.folder)
        self.assertEqual(
            (first["data"]["decision"], first["data"]["task_type"], first["data"]["request"]),  # type: ignore[index]
            ("RECOMMENDATION", None, "START"),
            msg="recommendation",
        )
        self.assertEqual(
            (second["data"]["decision"], second["data"]["mode"]),  # type: ignore[index]
            ("REJECTED", "read"),
            msg="rejection",
        )

    def test_the_folder_and_the_file_are_private(self) -> None:
        """0700 and 0600: the log names task types and providers."""
        self.log.record(TASK, STARTED, RouteMode.ROUTE)
        self.assertEqual(stat.S_IMODE(self.folder.stat().st_mode), 0o700, msg="folder mode")
        (path,) = self.folder.glob("agentsd-*.log")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, msg="file mode")

    def test_a_log_that_cannot_be_written_is_an_error_naming_the_file(self) -> None:
        """Never swallowed: the command that wanted the record fails with the cause."""
        blocker = Path(self._root.name) / "blocked"
        blocker.write_text("not a folder", encoding="utf-8")
        log = FileDecisionLog(make_work_log(blocker))
        with self.assertRaises(DecisionLogError, msg="unwritable") as caught:
            log.record(TASK, STARTED, RouteMode.ROUTE)
        self.assertIn("agentsd-", str(caught.exception), msg="names the file")


class InspectionLogTests(unittest.TestCase):
    """One record per account look, next to the decisions."""

    def test_a_look_is_one_record_in_the_same_private_file(self) -> None:
        """Provider, look, outcome and every proxy decision; appended after a decision record."""
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "logs"
            work_log = make_work_log(folder)
            FileDecisionLog(work_log).record(TASK, STARTED, RouteMode.ROUTE)
            FileInspectionLog(work_log).record(
                "openai",
                "account",
                "login=LOGGED_IN quota=SNAPSHOT",
                ("chatgpt.com:443=allow", "ab.chatgpt.com:443=refuse"),
            )
            decision, look = read_records(folder)
            (path,) = folder.glob("agentsd-*.log")
            mode = stat.S_IMODE(path.stat().st_mode)
        self.assertEqual(decision["action"], "route.decision", msg="the decision stays first")
        self.assertEqual(look["action"], "inspection.look", msg="the look")
        self.assertEqual(look["author"]["provider"], "openai", msg="the provider")  # type: ignore[index]
        self.assertEqual(
            look["data"],
            {
                "look": "account",
                "outcome": "login=LOGGED_IN quota=SNAPSHOT",
                "destinations": ["chatgpt.com:443=allow", "ab.chatgpt.com:443=refuse"],
            },
            msg="look, outcome and destinations",
        )
        self.assertEqual(mode, 0o600, msg="the file stays private")

    def test_an_outcome_with_line_breaks_is_still_one_line(self) -> None:
        """A server's error text must not forge or split log lines."""
        with tempfile.TemporaryDirectory() as root:
            FileInspectionLog(make_work_log(root)).record(
                "openai", "account", "failed\nINSPECTION forged\r\nx"
            )
            (path,) = Path(root).glob("agentsd-*.log")
            lines = path.read_text(encoding="utf-8").splitlines()
            (look,) = read_records(root)
        self.assertEqual(len(lines), 1, msg="exactly one line")
        self.assertEqual(
            look["data"]["outcome"],  # type: ignore[index]
            "failed\nINSPECTION forged\r\nx",
            msg="the text is kept and escaped, not split",
        )

    def test_no_destinations_are_an_empty_list(self) -> None:
        """A login look has no proxy."""
        with tempfile.TemporaryDirectory() as root:
            FileInspectionLog(make_work_log(root)).record("anthropic", "login", "LOGGED_IN")
            (look,) = read_records(root)
        self.assertEqual(look["data"]["destinations"], [], msg="empty")  # type: ignore[index]

    def test_a_log_that_cannot_be_written_is_an_error_naming_the_file(self) -> None:
        """Never swallowed."""
        with tempfile.TemporaryDirectory() as root:
            blocker = Path(root) / "blocked"
            blocker.write_text("not a folder", encoding="utf-8")
            with self.assertRaises(DecisionLogError, msg="unwritable") as caught:
                FileInspectionLog(make_work_log(blocker)).record("openai", "login", "LOGGED_IN")
        self.assertIn("agentsd-", str(caught.exception), msg="names the file")


if __name__ == "__main__":
    unittest.main()
