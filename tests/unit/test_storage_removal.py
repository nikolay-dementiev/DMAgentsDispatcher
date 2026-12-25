"""What `gc --apply` removes: what the report lists, decided again just before each removal."""

import unittest
from dataclasses import replace

from agents_dispatcher.application.errors import WorkLogError, WorkspaceError
from agents_dispatcher.application.storage_removal import ApplyStorage
from agents_dispatcher.application.storage_report import (
    FoundFile,
    FoundRun,
    Inventory,
    StorageReport,
    build_report,
    shortened,
)
from agents_dispatcher.domain.run import RunId, RunState
from tests.unit.test_storage_report import DAY, END, FACTS, FOUND, POLICY, SEEN, inventory

OTHER = RunId("9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d")
LATER = END + 10 * DAY


class Disk:
    """An inventory whose runs the test can change between the look and the removal."""

    def __init__(self, found: Inventory) -> None:
        """Start with what the first look sees."""
        self.found = found
        self.fresh = {run.run_id: run for run in found.runs}
        self.unread: tuple[tuple[str, str], ...] = ()

    def take(self) -> Inventory:
        """Return the first look."""
        return self.found

    def take_run(self, run_id: RunId) -> tuple[FoundRun | None, tuple[tuple[str, str], ...]]:
        """Return the run as it is now, and what of it could not be read."""
        return self.fresh.get(run_id), self.unread


class Remover:
    """Records what it was asked to remove."""

    def __init__(self) -> None:
        """Start with nothing held and nothing failing."""
        self.folders: list[RunId] = []
        self.repositories: list[str] = []
        self.scratch: list[str] = []
        self.held: set[RunId] = set()
        self.broken: set[RunId] = set()
        self.error: Exception = WorkspaceError("the folder could not be removed")

    def remove_folder(self, run_id: RunId, repo: str) -> bool:
        """Remove unless the test says it is held or broken."""
        if run_id in self.broken:
            raise self.error
        if run_id in self.held:
            return False
        self.folders.append(run_id)
        self.repositories.append(repo)
        return True

    def remove_scratch(self, path: str) -> None:
        """Note the path."""
        self.scratch.append(path)


def with_facts(run: FoundRun, **changes: object) -> FoundRun:
    """Return the run with other facts."""
    return replace(run, facts=replace(run.facts, **changes))  # type: ignore[arg-type]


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
        self.assertEqual(report.totals.removable_bytes, 0, msg="not counted as due")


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
        old = FoundFile("/state/runs/inspect/inspect-a", 5, LATER - DAY)
        report = build_report(inventory(runs=(), scratch=(old,)), shortened(POLICY, 1.0), LATER)
        self.assertFalse(report.items[0].gc_removes, msg="a login check may be using it")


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


class LeftoverTests(ApplyCase):
    """A folder that is gone while its lock stayed: the worktree record may have stayed too."""

    GONE = replace(
        FOUND,
        facts=replace(FACTS, folder_present=False),
        folder=None,
        folder_bytes=0,
        diagnostics_bytes=None,
        leftovers=True,
    )

    def test_they_are_listed_and_removed(self) -> None:
        """So a removal that stopped half way is finished by the next one."""
        self.disk = Disk(inventory(runs=(self.GONE,)))
        report = self.apply()
        self.assertEqual(self.remover.folders, [FOUND.run_id], msg="asked")
        self.assertEqual(
            outcomes(report)[-1], ("leftovers", "removed", "expired"), msg="said and done"
        )

    def test_of_a_young_or_held_run_they_are_not_listed(self) -> None:
        """Nothing to tell about them yet."""
        for facts in ({"state": RunState.RUNNING}, {"finished_at": LATER - DAY}):
            with self.subTest(facts=facts):
                run = with_facts(self.GONE, **facts)
                report = build_report(inventory(runs=(run,)), POLICY, LATER)
                self.assertNotIn("leftovers", [i.kind for i in report.items], msg="quiet")


class WorkLogTests(ApplyCase):
    """The work log takes the record of each Git call."""

    def test_a_log_that_cannot_be_written_fails_the_item_and_keeps_the_report(self) -> None:
        """What was removed before is still told."""
        second = replace(FOUND, run_id=OTHER)
        self.disk = Disk(inventory(runs=(FOUND, second)))
        self.remover.error = WorkLogError("the log is full")
        self.remover.broken.add(OTHER)
        report = self.apply()
        self.assertEqual(self.remover.folders, [FOUND.run_id], msg="the first went")
        failed = [item for item in report.items if item.outcome == "failed"]
        self.assertIn("the log is full", failed[0].error or "", msg="the second is named")

    def test_the_notes_of_an_error_reach_the_answer(self) -> None:
        """They say what could not be unlocked."""
        error = WorkspaceError("Permission denied")
        error.add_note("the unlocker did not start")
        self.remover.error = error
        self.remover.broken.add(FOUND.run_id)
        report = self.apply()
        self.assertIn("unlocker did not start", report.items[-1].error or "", msg="why")


class SecondLookTests(ApplyCase):
    """What the look just before a removal gives."""

    def test_the_repository_is_the_one_it_read(self) -> None:
        """So the removal needs no second way into the store."""
        self.disk.fresh[FOUND.run_id] = replace(FOUND, repo="/work/repo")
        self.apply()
        self.assertEqual(self.remover.repositories, ["/work/repo"], msg="handed over")

    def test_what_it_cannot_read_is_named(self) -> None:
        """Each place once, beside the places of the first look."""
        self.disk.found = inventory(failed=(("/state/a", "denied"),))
        self.disk.unread = (("/state/a", "denied"), ("/state/b", "gone bad"))
        report = self.apply()
        self.assertEqual(
            report.failed, (("/state/a", "denied"), ("/state/b", "gone bad")), msg="named"
        )


class OneLineTests(ApplyCase):
    """A removal that failed."""

    def test_a_run_has_one_failed_item_with_its_folder(self) -> None:
        """Not the same error for the diagnostics and again for the folder."""
        self.remover.broken.add(FOUND.run_id)
        report = self.apply()
        failed = [item for item in report.items if item.outcome == "failed"]
        self.assertEqual(
            [(item.kind, item.path, item.bytes) for item in failed],
            [("folder", FOUND.folder, FOUND.folder_bytes)],
            msg="one, with the whole folder",
        )
        self.assertNotIn("diagnostics", [item.kind for item in report.items], msg="not twice")

    def test_a_system_error_fails_its_own_item_only(self) -> None:
        """The next run is still removed."""
        second = replace(FOUND, run_id=OTHER)
        self.disk = Disk(inventory(runs=(FOUND, second)))
        self.remover.error = PermissionError("denied")
        self.remover.broken.add(FOUND.run_id)
        report = self.apply()
        self.assertEqual(self.remover.folders, [OTHER], msg="went on")
        self.assertIn("failed", [item.outcome for item in report.items], msg="named")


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
