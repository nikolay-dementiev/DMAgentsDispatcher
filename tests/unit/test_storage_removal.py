"""What `gc --apply` removes: what the report lists, decided again just before each removal."""

import unittest
from dataclasses import replace

from agents_dispatcher.application.errors import WorkspaceError
from agents_dispatcher.application.storage_removal import ApplyStorage
from agents_dispatcher.application.storage_report import (
    FoundFile,
    FoundRun,
    Inventory,
    StorageReport,
    build_report,
    shortened,
)
from agents_dispatcher.domain.retention import RunFacts, Sighting
from agents_dispatcher.domain.run import RunId, RunState
from tests.unit.test_storage_report import DAY, END, FOUND, POLICY, SEEN, inventory

OTHER = RunId("9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d")
LATER = END + 10 * DAY


class Disk:
    """An inventory whose runs the test can change between the look and the removal."""

    def __init__(self, found: Inventory) -> None:
        """Start with what the first look sees."""
        self.found = found
        self.fresh = {run.run_id: run for run in found.runs}

    def take(self) -> Inventory:
        """Return the first look."""
        return self.found

    def take_run(self, run_id: RunId) -> tuple[FoundRun | None, tuple[Sighting, ...]]:
        """Return the run as it is now."""
        return self.fresh.get(run_id), self.found.seen


class Remover:
    """Records what it was asked to remove."""

    def __init__(self) -> None:
        """Start with nothing held and nothing failing."""
        self.folders: list[RunId] = []
        self.scratch: list[str] = []
        self.held: set[RunId] = set()
        self.broken: set[RunId] = set()

    def remove_folder(self, run_id: RunId) -> bool:
        """Remove unless the test says it is held or broken."""
        if run_id in self.broken:
            message = "the folder could not be removed"
            raise WorkspaceError(message)
        if run_id in self.held:
            return False
        self.folders.append(run_id)
        return True

    def remove_scratch(self, path: str) -> None:
        """Note the path."""
        self.scratch.append(path)


def with_facts(run: FoundRun, **changes: object) -> FoundRun:
    """Return the run with other facts."""
    facts: RunFacts = replace(run.facts, **changes)  # type: ignore[arg-type]
    return replace(run, facts=facts)


def outcomes(report: StorageReport) -> list[tuple[str, str | None, str]]:
    """Return what, what was done and why."""
    return [(item.kind, item.outcome, item.because.value) for item in report.items]


class ApplyCase(unittest.TestCase):
    """One ended run, ten days old."""

    def setUp(self) -> None:
        """Lay out the disk and the remover."""
        self.disk = Disk(inventory())
        self.remover = Remover()

    def apply(self, now: float = LATER) -> StorageReport:
        """Run the removal."""
        return ApplyStorage(self.disk, self.remover, POLICY, lambda: now).apply()


# The only copy old enough by its own time too: ten days seen, seven asked.
OLD_ONLY_COPY = replace(POLICY, ages=replace(POLICY.ages, rescue_s=7 * DAY))


class RemovedTests(ApplyCase):
    """What goes."""

    def test_an_expired_folder_goes_with_its_diagnostics(self) -> None:
        """One removal, both lines; the text is not touched."""
        report = self.apply()
        self.assertEqual(self.remover.folders, [FOUND.run_id], msg="once")
        self.assertEqual(
            outcomes(report),
            [
                ("task and report", None, "not_yet"),
                ("diagnostics", "removed", "expired"),
                ("folder", "removed", "expired"),
            ],
            msg="what was done",
        )
        self.assertEqual(report.totals.removed_bytes, 1000, msg="freed")

    def test_nothing_young_goes(self) -> None:
        """Two days."""
        self.disk = Disk(inventory(seen=SEEN[:3]))
        report = self.apply(END + 2 * DAY)
        self.assertEqual(self.remover.folders, [], msg="kept")
        self.assertEqual(report.totals.removed_bytes, 0, msg="nothing")

    def test_an_only_copy_stays_however_old(self) -> None:
        """Its removal comes with its warning, not before."""
        self.disk = Disk(inventory(runs=(with_facts(FOUND, result_branch=None),)))
        report = ApplyStorage(self.disk, self.remover, OLD_ONLY_COPY, lambda: LATER).apply()
        self.assertTrue(report.items[-1].removable, msg="old enough")
        self.assertEqual(self.remover.folders, [], msg="kept")
        self.assertIsNone(report.items[-1].outcome, msg="listed, not done")


class DecidedAgainTests(ApplyCase):
    """A run can change between the list and the removal."""

    def test_a_run_that_changed_is_judged_as_it_is_now(self) -> None:
        """Quarantined, or without its branch after all."""
        for changes, because in (
            ({"state": RunState.QUARANTINED}, "quarantined"),
            ({"result_branch": None}, "not_yet"),
        ):
            with self.subTest(changes=changes):
                self.setUp()
                self.disk.fresh[FOUND.run_id] = with_facts(FOUND, **changes)
                report = self.apply()
                self.assertEqual(self.remover.folders, [], msg="kept")
                self.assertEqual(report.items[-1].because.value, because, msg="said as it is")
                self.assertIsNone(report.items[-1].outcome, msg="not removed")

    def test_a_folder_already_gone_is_reported_as_removed(self) -> None:
        """Another cleanup was first."""
        del self.disk.fresh[FOUND.run_id]
        report = self.apply()
        self.assertEqual(self.remover.folders, [], msg="nothing to do")
        self.assertEqual(report.items[-1].outcome, "removed", msg="it is gone")

    def test_a_folder_a_process_still_holds_stays(self) -> None:
        """The remover says so."""
        self.remover.held.add(FOUND.run_id)
        report = self.apply()
        self.assertEqual(
            outcomes(report)[1:],
            [("diagnostics", None, "in_use"), ("folder", None, "in_use")],
            msg="kept and named",
        )
        self.assertFalse(report.items[-1].removable, msg="not removable now")


class MarkTests(unittest.TestCase):
    """What the preview says `gc --apply` would take."""

    def test_only_what_is_removed_today_is_marked_and_counted(self) -> None:
        """A due text is old enough and stays; a folder goes with its diagnostics."""
        report = build_report(inventory(), shortened(POLICY, 7 * DAY), END + 10 * DAY)
        self.assertEqual(
            [(item.kind, item.removable, item.gc_removes) for item in report.items],
            [
                ("task and report", True, False),
                ("diagnostics", True, True),
                ("folder", True, True),
            ],
            msg="marks",
        )
        self.assertEqual(report.totals.removable_bytes, 1000, msg="what gc would free")

    def test_a_folder_whose_diagnostics_are_young_is_not_marked(self) -> None:
        """The diagnostics would go with it."""
        young = replace(POLICY, ages=replace(POLICY.ages, diagnostics_s=20 * DAY))
        report = build_report(inventory(), young, LATER)
        self.assertEqual([item.gc_removes for item in report.items], [False] * 3, msg="kept")

    def test_an_expired_only_copy_is_not_marked(self) -> None:
        """Nor its diagnostics, which would go with it."""
        lost = with_facts(FOUND, result_branch=None)
        report = build_report(inventory(runs=(lost,)), OLD_ONLY_COPY, LATER)
        self.assertTrue(report.items[-1].removable, msg="old enough")
        self.assertEqual([item.gc_removes for item in report.items], [False] * 3, msg="kept")


class ShortenedTests(unittest.TestCase):
    """`--older-than`."""

    def test_it_shortens_the_data_of_runs_and_nothing_else(self) -> None:
        """Never the only copy, never the log files; a longer age shortens nothing."""
        short = shortened(POLICY, DAY)
        ages = short.ages
        self.assertEqual(
            (ages.text_s, ages.diagnostics_s, ages.sandbox_s), (DAY, DAY, DAY), msg="runs"
        )
        self.assertEqual(
            (ages.rescue_s, short.log_s), (30 * DAY, 90 * DAY), msg="only copy and logs"
        )
        self.assertEqual(shortened(POLICY, 400 * DAY), POLICY, msg="never longer")


class FailureTests(ApplyCase):
    """A removal that does not work."""

    def test_it_is_named_and_the_others_still_go(self) -> None:
        """Two runs, the first broken."""
        second = replace(FOUND, run_id=OTHER)
        self.disk = Disk(inventory(runs=(FOUND, second)))
        self.remover.broken.add(FOUND.run_id)
        report = self.apply()
        self.assertEqual(self.remover.folders, [OTHER], msg="the other one")
        broken = [item for item in report.items if item.outcome == "failed"]
        self.assertEqual({item.run_id for item in broken}, {FOUND.run_id}, msg="named")
        self.assertIn("could not be removed", broken[0].error or "", msg="with the reason")
        self.assertEqual(report.totals.removed_bytes, 1000, msg="only what went")


class ScratchTests(ApplyCase):
    """What the login inspector left behind."""

    def test_old_scratch_goes_and_young_scratch_stays(self) -> None:
        """Seven days by its own time and by the time the account was seen."""
        old = FoundFile("/state/runs/inspect/inspect-a", 5, END)
        young = FoundFile("/state/runs/inspect/inspect-b", 5, LATER - DAY)
        self.disk = Disk(inventory(runs=(), scratch=(old, young), seen=SEEN))
        report = self.apply()
        self.assertEqual(self.remover.scratch, [old.path], msg="only the old one")
        self.assertEqual(
            outcomes(report),
            [("inspector scratch", "removed", "expired"), ("inspector scratch", None, "not_yet")],
            msg="both listed",
        )


if __name__ == "__main__":
    unittest.main()
