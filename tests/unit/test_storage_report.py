"""What `storage` and `gc` say: every stored thing, whether it would go, and why."""

import unittest
from dataclasses import replace

from agents_dispatcher.application.storage_report import (
    FoundFile,
    FoundRun,
    Inventory,
    ReportItem,
    StoragePolicy,
    build_report,
)
from agents_dispatcher.domain.retention import Ages, Because, RunFacts, Sighting
from agents_dispatcher.domain.routing import TaskMode
from agents_dispatcher.domain.run import RunId, RunState

DAY = 86400.0
END = 1000.0 * DAY
RUN = "3f2b8c1e-5d4a-4b7e-9c3a-1f2e3d4c5b6a"
POLICY = StoragePolicy(
    Ages(30 * DAY, 7 * DAY, 7 * DAY, 30 * DAY), log_s=90 * DAY, scratch_s=7 * DAY
)
FACTS = RunFacts(
    state=RunState.TERMINAL,
    mode=TaskMode.WRITE,
    finished_at=END,
    released_at=None,
    absence_verified_at=None,
    result_branch="agentsd/result",
    kept_reason=None,
    folder_present=True,
)
FOUND = FoundRun(
    run_id=RunId(RUN),
    facts=FACTS,
    text_bytes=10,
    folder="/state/runs/agentsd-run-x",
    folder_bytes=1000,
    diagnostics_bytes=100,
)
SEEN = tuple(Sighting(END + day * DAY, "boot", day * DAY) for day in range(11))


def inventory(**changes: object) -> Inventory:
    """Return one ended run seen for ten days, with the changes."""
    base = Inventory(runs=(FOUND,), files=(), unknown=(), seen=SEEN, store_bytes=4096, failed=())
    return replace(base, **changes)  # type: ignore[arg-type]


def shown(items: tuple[ReportItem, ...]) -> list[tuple[str, int, bool, str]]:
    """Return what, how much, whether it would go and why."""
    return [(item.kind, item.bytes, item.removable, item.because.value) for item in items]


class ScratchAgeTests(unittest.TestCase):
    """A scratch folder is old only when both clocks say so."""

    def judged(
        self, written_at: float, now: float, seen: tuple[Sighting, ...] = SEEN
    ) -> tuple[bool, str]:
        """Return whether one scratch folder goes and why."""
        scratch = (FoundFile("/state/runs/inspect/inspect-a", 5, written_at),)
        report = build_report(inventory(runs=(), scratch=scratch, seen=seen), POLICY, now)
        return report.items[0].gc_removes, report.items[0].because.value

    def test_both_times_must_have_passed(self) -> None:
        """Seven days of each."""
        now = END + 10 * DAY
        self.assertEqual(self.judged(END, now), (True, "expired"), msg="old")
        self.assertEqual(self.judged(END, now, SEEN[:3]), (False, "not_yet"), msg="seen 2 days")
        self.assertEqual(
            self.judged(END, END + DAY), (False, "not_yet"), msg="seen ten days, the clock one"
        )

    def test_a_time_in_the_future_is_named(self) -> None:
        """A clock that moved."""
        self.assertEqual(
            self.judged(END + 20 * DAY, END + 10 * DAY), (False, "end_in_future"), msg="said"
        )


class RunItemTests(unittest.TestCase):
    """The three kinds of data of a run."""

    def test_each_kind_is_judged_by_its_own_time(self) -> None:
        """Ten days: diagnostics and folder go, the text stays; no byte is counted twice."""
        report = build_report(inventory(), POLICY, END + 10 * DAY)
        self.assertEqual(
            shown(report.items),
            [
                ("task and report", 10, False, "not_yet"),
                ("diagnostics", 100, True, "expired"),
                ("folder", 900, True, "expired"),
            ],
            msg="by kind",
        )
        self.assertEqual(report.totals.removable_bytes, 1000, msg="what would be freed")
        self.assertEqual(report.totals.folder_bytes, 1000, msg="the run folders")
        self.assertEqual(report.totals.runs, 1, msg="runs")

    def test_the_folder_waits_for_the_diagnostics_in_it(self) -> None:
        """Removing the folder removes them too, so it cannot go before they may."""
        policy = replace(POLICY, ages=Ages(30 * DAY, 20 * DAY, 7 * DAY, 30 * DAY))
        report = build_report(inventory(), policy, END + 10 * DAY)
        diagnostics, folder = report.items[1:]
        self.assertEqual(folder.because.value, "not_yet", msg="waits")
        self.assertEqual(folder.not_before, diagnostics.not_before, msg="until they may go")

    def test_what_is_not_there_is_not_listed(self) -> None:
        """A removed folder leaves the text."""
        gone = replace(
            FOUND,
            facts=replace(FACTS, folder_present=False),
            folder=None,
            folder_bytes=0,
            diagnostics_bytes=None,
        )
        report = build_report(inventory(runs=(gone,)), POLICY, END + 10 * DAY)
        self.assertEqual([item.kind for item in report.items], ["task and report"], msg="only")

    def test_an_only_copy_says_so_and_when_at_the_earliest(self) -> None:
        """No result branch."""
        lost = replace(FOUND, facts=replace(FACTS, result_branch=None))
        report = build_report(inventory(runs=(lost,)), POLICY, END + 10 * DAY)
        folder = report.items[-1]
        self.assertEqual(
            (folder.only_copy, folder.removable, folder.not_before),
            (True, False, END + 30 * DAY),
            msg="thirty days",
        )

    def test_a_quarantined_run_keeps_everything(self) -> None:
        """Whatever its age."""
        held = replace(FOUND, facts=replace(FACTS, state=RunState.QUARANTINED))
        report = build_report(inventory(runs=(held,)), POLICY, END + 99 * DAY)
        self.assertEqual({item.because for item in report.items}, {Because.QUARANTINED}, msg="kept")


class OtherItemTests(unittest.TestCase):
    """Log files, what no run made, and what could not be read."""

    def test_a_log_file_has_its_own_time(self) -> None:
        """Ten days are not ninety."""
        log = FoundFile("/state/logs/agentsd-2000-01-01.log", 50, END - 1)
        report = build_report(inventory(runs=(), files=(log,)), POLICY, END + 10 * DAY)
        self.assertEqual(shown(report.items), [("log", 50, False, "not_yet")], msg="stays")
        self.assertEqual(report.totals.log_bytes, 50, msg="logs")

    def test_the_log_of_a_run_that_is_not_over_stays_for_it(self) -> None:
        """A later cleanup reads it."""
        log = FoundFile("/state/logs/runs/x/run.log", 50, END - 100 * DAY, held=True)
        report = build_report(inventory(runs=(), files=(log,)), POLICY, END + 100 * DAY)
        self.assertEqual(shown(report.items), [("log", 50, False, "not_ended")], msg="held")

    def test_what_no_run_made_is_never_removed(self) -> None:
        """A stray folder in the run area."""
        stray = FoundFile("/state/runs/notes", 4096, END - 999 * DAY)
        report = build_report(inventory(runs=(), unknown=(stray,)), POLICY, END + 10 * DAY)
        self.assertEqual(shown(report.items), [("unknown", 4096, False, "unknown")], msg="kept")

    def test_what_could_not_be_read_is_passed_on(self) -> None:
        """Never silently left out."""
        report = build_report(inventory(failed=(("/state/runs/a", "denied"),)), POLICY, END)
        self.assertEqual(report.failed, (("/state/runs/a", "denied"),), msg="told")


if __name__ == "__main__":
    unittest.main()
