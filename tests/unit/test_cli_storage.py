"""`agentsd storage` and `agentsd gc`: the JSON and the text of one report."""

import unittest
from dataclasses import replace

from agents_dispatcher.application.errors import RunStoreError
from agents_dispatcher.application.storage_report import ReportItem, StorageReport, Totals
from agents_dispatcher.domain.retention import Because
from agents_dispatcher.domain.run import RunId
from tests.support.cli_book import Book, invoke
from tests.support.reply import reply_success

RUN = RunId("3f2b8c1e-5d4a-4b7e-9c3a-1f2e3d4c5b6a")
DAY = 86400.0


def item(kind: str, size: int, **changes: object) -> ReportItem:
    """Return one item of an ended run that stays for now."""
    values: dict[str, object] = {
        "run_id": RUN,
        "kind": kind,
        "path": "/state/runs/agentsd-run-x",
        "bytes": size,
        "removable": False,
        "because": Because.NOT_YET,
        "not_before": 30 * DAY,
        "ended_at": DAY,
    }
    return ReportItem(**(values | changes))  # type: ignore[arg-type]


def report(*items: ReportItem, failed: tuple[tuple[str, str], ...] = ()) -> StorageReport:
    """Return a report of these items."""
    removable = sum(one.bytes for one in items if one.removable)
    return StorageReport(items, Totals(1, 61440, 0, 2048, removable), failed)


def apply(argv: list[str], answer: StorageReport) -> tuple[int, str, list[float | None]]:
    """Run a removal and return the exit code, what it printed and the ages it was built with."""
    book = Book()
    book.storage_removal.answer = answer
    outcome = invoke(argv, book)
    return outcome.code, outcome.stdout, book.storage_removal.older_than


def run(argv: list[str], answer: StorageReport, error: Exception | None = None) -> tuple[int, str]:
    """Run the command against a report and return the exit code and what it printed."""
    book = Book()
    book.storage_reading.answer = answer
    book.storage_reading.error = error
    outcome = invoke(argv, book)
    return outcome.code, outcome.stdout


GONE = item(
    "folder", 2048, removable=True, because=Because.EXPIRED, not_before=None, gc_removes=True
)
DUE = item(
    "task and report", 10, path=None, removable=True, because=Because.EXPIRED, not_before=None
)
ONLY = item("folder", 300, only_copy=True)


class JsonTests(unittest.TestCase):
    """What a program reads."""

    def test_an_item_says_what_would_happen_and_why(self) -> None:
        """Every member of one item."""
        code, printed = run(["storage"], report(ONLY))
        loaded = reply_success(printed)
        assert isinstance(loaded, dict)  # noqa: S101 - a test of the printed shape
        self.assertEqual(code, 0, msg="done")
        self.assertEqual(
            loaded["items"],
            [
                {
                    "run_id": RUN.value,
                    "kind": "folder",
                    "path": "/state/runs/agentsd-run-x",
                    "bytes": 300,
                    "action": "keep",
                    "because": "not_yet",
                    "only_copy": True,
                    "ended_at": "1970-01-02T00:00:00Z",
                    "removes_at": "1970-01-31T00:00:00Z",
                }
            ],
            msg="the item",
        )
        self.assertNotIn("applied", loaded, msg="storage is not a removal")

    def test_gc_says_that_nothing_was_removed(self) -> None:
        """A preview."""
        loaded = reply_success(run(["gc"], report(GONE))[1])
        assert isinstance(loaded, dict)  # noqa: S101 - a test of the printed shape
        self.assertEqual(loaded["applied"], False, msg="preview")

    def test_what_could_not_be_read_is_a_warning_too(self) -> None:
        """Never silently left out."""
        printed = run(["gc"], report(failed=(("/state/runs/a", "denied"),)))[1]
        self.assertIn('"STORAGE_UNREAD"', printed, msg="warned")
        self.assertIn('"/state/runs/a"', printed, msg="named")


class TextTests(unittest.TestCase):
    """What a person reads."""

    def text(self, command: str, answer: StorageReport) -> str:
        """Return the text form."""
        return run([command, "--format", "text"], answer)[1]

    def test_gc_on_an_account_with_nothing(self) -> None:
        """One line."""
        self.assertEqual(self.text("gc", report()), "Nothing to remove.\n", msg="empty")

    def test_gc_lists_what_would_go_and_what_stays(self) -> None:
        """Both parts and the sum."""
        printed = self.text("gc", report(GONE, ONLY))
        self.assertIn("WOULD REMOVE (nothing was changed", printed, msg="heading")
        self.assertIn(f"run {RUN.value}  folder  2.0 KB  ended 1970-01-02", printed, msg="goes")
        self.assertIn("STAYS", printed, msg="second part")
        self.assertIn("ONLY COPY  300 B  not before 1970-01-31: /state/", printed, msg="only copy")
        self.assertIn("Would free 2.0 KB.", printed, msg="sum")

    def test_storage_shows_the_sizes_and_groups_by_kind(self) -> None:
        """The first line and one heading per kind."""
        printed = self.text("storage", report(item("task and report", 10, path=None), ONLY))
        self.assertIn(
            "Runs: 1   Store: 60 KB   Logs: 0 B   Run folders: 2.0 KB", printed, msg="sizes"
        )
        self.assertIn("\ntask and report: 10 B\n", printed, msg="group")
        self.assertIn("\nfolder: 300 B\n", printed, msg="group")

    def test_a_run_that_is_not_over_says_who_closes_it(self) -> None:
        """A dead supervisor leaves such a run."""
        live = item("folder", 5, because=Because.NOT_ENDED, not_before=None, ended_at=None)
        printed = self.text("storage", report(live))
        self.assertIn("is closed at the next start", printed, msg="said")

    def test_log_files_that_stay_are_counted_not_listed(self) -> None:
        """Many of them would bury the rest."""
        logs = [item("log", 10, run_id=None, path=f"/logs/{n}", ended_at=None) for n in range(3)]
        printed = self.text("gc", report(*logs))
        self.assertIn("log files (3)  30 B  not old enough yet", printed, msg="counted")
        self.assertNotIn("/logs/0", printed, msg="not listed")

    def test_log_files_that_stay_are_counted_by_their_reason(self) -> None:
        """A log held for a run is not called young."""
        logs = [
            item("log", 10, run_id=None, path="/logs/a", ended_at=None),
            item("log", 20, run_id=None, path="/logs/b", ended_at=None, because=Because.NOT_ENDED),
        ]
        printed = self.text("gc", report(*logs))
        self.assertIn("log files (1)  10 B  not old enough yet", printed, msg="young")
        self.assertIn("log files (1)  20 B  until the run ends", printed, msg="held")

    def test_a_time_no_calendar_holds_is_not_named(self) -> None:
        """A huge retention time means never; it must not lose the whole answer."""
        printed = self.text("gc", report(item("text", 10, not_before=1e12)))
        self.assertIn("not old enough yet", printed, msg="said without a date")


class ApplyTests(unittest.TestCase):
    """`gc --apply`."""

    def test_the_answer_says_what_was_done(self) -> None:
        """Removed, and what is due but not removed by this version."""
        code, printed, ages = apply(
            ["gc", "--apply"], report(replace(GONE, outcome="removed"), DUE)
        )
        loaded = reply_success(printed)
        assert isinstance(loaded, dict)  # noqa: S101 - a test of the printed shape
        self.assertEqual((code, ages), (0, [None]), msg="done, with the times of the settings")
        self.assertEqual(loaded["applied"], True, msg="applied")
        self.assertEqual([i["action"] for i in loaded["items"]], ["removed", "due"], msg="actions")
        self.assertIn("removed_bytes", loaded["totals"], msg="freed")

    def test_a_removal_that_failed_ends_with_exit_1_and_says_why(self) -> None:
        """The rest of the answer is there."""
        broken = replace(GONE, outcome="failed", error="denied")
        code, printed, _ = apply(["gc", "--apply", "--format", "text"], report(broken))
        self.assertEqual(code, 1, msg="failed")
        self.assertIn("FAILED", printed, msg="heading")
        self.assertIn("denied", printed, msg="why")

    def test_the_text_keeps_removed_due_and_staying_apart(self) -> None:
        """Nobody has to guess what happened."""
        done = report(replace(GONE, outcome="removed"), DUE, ONLY)
        printed = apply(["gc", "--apply", "--format", "text"], done)[1]
        self.assertIn(f"REMOVED\n  run {RUN.value}  folder  2.0 KB", printed, msg="removed")
        self.assertIn("OLD ENOUGH, NOT REMOVED BY THIS VERSION", printed, msg="due")
        self.assertIn("STAYS", printed, msg="stays")
        self.assertNotIn("WOULD", printed, msg="not a preview")

    def test_freed_is_what_was_removed_and_a_failed_line_names_its_folder(self) -> None:
        """One removal went and one did not."""
        done = report(replace(GONE, outcome="removed"), replace(GONE, outcome="failed", error="no"))
        done = replace(done, totals=replace(done.totals, removable_bytes=4096, removed_bytes=1024))
        printed = apply(["gc", "--apply", "--format", "text"], done)[1]
        self.assertIn("Freed 1.0 KB.", printed, msg="removed only")
        failed = printed.split("FAILED\n")[1].splitlines()[0]
        self.assertIn(f"no: {GONE.path}", failed, msg="where")

    def test_nothing_to_do_is_said(self) -> None:
        """One line."""
        printed = apply(["gc", "--apply", "--format", "text"], report())[1]
        self.assertEqual(printed, "Nothing to remove.\n", msg="empty")

    def test_an_age_shortens_the_times_for_this_call(self) -> None:
        """Days, hours, minutes and seconds."""
        for text, seconds in (("2d", 2 * DAY), ("36h", 129600.0), ("5m", 300.0), ("45s", 45.0)):
            with self.subTest(age=text):
                argv = ["gc", "--apply", "--older-than", text, "--confirm"]
                self.assertEqual(apply(argv, report())[2], [seconds], msg="seconds")

    def test_what_is_half_said_removes_nothing(self) -> None:
        """Exit 2 before anything is built."""
        for argv in (
            ["gc", "--older-than", "2d"],
            ["gc", "--apply", "--older-than", "2d"],
            ["gc", "--older-than", "2d", "--confirm"],
            ["gc", "--confirm"],
            ["gc", "--apply", "--confirm"],
            ["gc", "--apply", "--older-than", "2", "--confirm"],
            ["gc", "--apply", "--older-than", "0d", "--confirm"],
        ):
            with self.subTest(argv=argv):
                code, _, ages = apply(argv, report())
                self.assertEqual((code, ages), (2, []), msg="refused")


class FailureTests(unittest.TestCase):
    """A store that cannot be read."""

    def test_it_is_an_error_with_exit_1(self) -> None:
        """Not an empty report."""
        code, printed = run(["gc"], report(), RunStoreError("run store: broken"))
        self.assertEqual(code, 1, msg="failed")
        self.assertIn("run store: broken", printed, msg="says why")


if __name__ == "__main__":
    unittest.main()
