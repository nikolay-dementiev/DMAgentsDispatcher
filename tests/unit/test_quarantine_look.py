"""Tests of the look at a held run: the facts it builds and how it reads the cleanup result."""

import tempfile
import unittest
import uuid
from pathlib import Path

from agents_dispatcher.adapters.system.process_table import LibprocProcessTable
from agents_dispatcher.adapters.system.quarantine_look import QuarantineLook
from agents_dispatcher.adapters.system.sqlite_run_store import SqliteRunStore
from agents_dispatcher.application.containment import CleanupResult, CleanupVerdict
from agents_dispatcher.application.ports import (
    AcceptedRun,
    FinishRecord,
    LoggedProcesses,
    ProcessIdentity,
)
from agents_dispatcher.domain.attribution import Attributed, LoggedProcess, RunFacts, Source
from agents_dispatcher.domain.process import ProcessKey
from agents_dispatcher.domain.run import Limits, RunId, RunState, Survivor, TerminalReason
from tests.support.logged_kit import FixedBoot, FixedReader
from tests.support.routing import ROUTING
from tests.support.run_spies import RUN_ID

QUARANTINED_AT = 2000.5
SURVIVORS = (
    Survivor(pid=901, start_time=1234.5, sources=("group", "marker")),
    Survivor(pid=902, start_time=1240.25, sources=("folder",)),
)
KEPT = FinishRecord(TerminalReason.COMPLETED, None, 0, None, 0, 3.5, "{}")


class LookCase(unittest.TestCase):
    """A store holding the default run in quarantine, and a look over a scripted cleanup."""

    def setUp(self) -> None:
        """Quarantine the default run at a known time."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.run_area = Path(directory.name).resolve() / "runs"
        self.store = SqliteRunStore(
            str(Path(directory.name) / "runs.sqlite3"), epoch_s=lambda: QUARANTINED_AT, busy_s=2.0
        )
        self.store.accept(AcceptedRun(RUN_ID, "/work/example", "task", Limits(60.0, 1024), ROUTING))
        self.store.claim(RUN_ID, ProcessIdentity(pgid=4321, start_time_s=55.5))
        self.store.set_state(RUN_ID, RunState.FINALIZING)
        self.store.quarantine(RUN_ID, KEPT, SURVIVORS)
        self.seen: list[RunFacts] = []
        self.answer = CleanupResult(CleanupVerdict.OBSERVED_EMPTY, 2, (), (), (), frozenset())

    def cleanup(self, facts: RunFacts) -> CleanupResult:
        """Record the facts and return the scripted answer."""
        self.seen.append(facts)
        return self.answer

    def look(self) -> QuarantineLook:
        """Build the look under test."""
        return QuarantineLook(
            self.store,
            LibprocProcessTable(),
            run_area=str(self.run_area),
            containment=self.cleanup,
            protected=lambda _marker: frozenset(),
        )


class BoundTests(LookCase):
    """The upper bound of a folder match in a re-check."""

    def test_a_run_quarantined_at_its_own_end_is_bounded_by_the_quarantine_time(self) -> None:
        """No bound was stored: the moment it was held is the bound."""
        self.look().look(RUN_ID)
        self.assertEqual(self.seen[0].path_until, QUARANTINED_AT, "the quarantine time")

    def test_a_swept_run_is_bounded_by_the_bound_the_sweep_stored(self) -> None:
        """Never by the quarantine time, which is later than the shell the sweep spared."""
        swept = RunId(str(uuid.uuid4()))
        self.store.accept(AcceptedRun(swept, "/work/example", "task", Limits(60.0, 1024), ROUTING))
        self.store.claim(swept, ProcessIdentity(pgid=4322, start_time_s=56.5))
        self.store.quarantine(swept, KEPT, (), path_until=1500.25)
        self.look().look(swept)
        self.assertEqual(self.seen[0].path_until, 1500.25, "the stored bound")


class UnreadableTests(LookCase):
    """What the cleanup could not rule out is passed on, not dropped."""

    def test_unreadable_processes_reach_the_result_by_name(self) -> None:
        """An empty verdict still carries the later processes whose paths were refused."""
        self.answer = CleanupResult(
            CleanupVerdict.OBSERVED_EMPTY, 2, (), (), (), frozenset(), (ProcessKey(5, 1.0),)
        )
        self.assertEqual(self.look().look(RUN_ID).unreadable, ("pid 5",), msg="named")


class ResidualTests(LookCase):
    """A process the cleanup must not signal but that holds the sandbox is reported by name."""

    def test_a_residual_holding_the_folder_reaches_the_result_by_name(self) -> None:
        """Empty of the run's own processes, yet not free to remove."""
        self.answer = CleanupResult(
            CleanupVerdict.OBSERVED_EMPTY, 2, (), (), (ProcessKey(7, 1.0),), frozenset()
        )
        found = self.look().look(RUN_ID)
        self.assertEqual(found.residual, ("pid 7",), msg="named")
        self.assertTrue(found.empty, msg="and the run itself is still shown empty")


class FactsTests(LookCase):
    """What the look tells the cleanup about the run."""

    def test_the_facts_hold_the_survivors_the_marker_the_folders_and_the_upper_bound(self) -> None:
        """The persisted survivors are remembered; folder matches stop at the quarantine time."""
        self.look().look(RUN_ID)
        facts = self.seen[0]
        self.assertEqual(facts.marker, RUN_ID.value, msg="the run marker")
        self.assertEqual(
            facts.remembered,
            frozenset({ProcessKey(901, 1234.5), ProcessKey(902, 1240.25)}),
            msg="the survivors are remembered by pid and start time",
        )
        self.assertEqual(facts.path_until, QUARANTINED_AT, msg="a later process is not the run's")
        sandbox = (self.run_area / RUN_ID.sandbox_name).resolve()
        self.assertEqual(
            facts.roots, (str(sandbox), str(sandbox / "worktree")), msg="the kept folders"
        )

    def test_a_group_that_is_not_provably_the_runs_is_not_attributed(self) -> None:
        """The stored leader is long gone and its start time is not checkable here."""
        self.look().look(RUN_ID)
        self.assertEqual(self.seen[0].group, -1, msg="no group")


class ResultTests(LookCase):
    """How the cleanup's verdict becomes the answer."""

    def test_an_observed_empty_run_is_reported_empty(self) -> None:
        """Nothing is left."""
        found = self.look().look(RUN_ID)
        self.assertEqual((found.empty, found.survivors), (True, ()), msg="empty")

    def test_a_cleanup_that_is_uncertain_reports_the_survivors_with_their_sources(self) -> None:
        """What could not be ended or shown gone is named."""
        stubborn = Attributed(ProcessKey(4242, 777.0), frozenset({Source.MARKER, Source.GROUP}))
        self.answer = CleanupResult(
            CleanupVerdict.CLEANUP_UNCERTAIN, 8, (), (stubborn,), (), frozenset()
        )
        found = self.look().look(RUN_ID)
        self.assertFalse(found.empty, msg="not empty")
        self.assertEqual(
            found.survivors, (Survivor(4242, 777.0, ("group", "marker")),), msg="the survivor"
        )


class LoggedLayerTests(LookCase):
    """What a look gives the cleanup from the work log, and what it says when the log is short."""

    def look_with(
        self, processes: tuple[LoggedProcess, ...], problem: str | None
    ) -> QuarantineLook:
        """Build the look over a reader that returns `processes` and a boot that is known."""
        return QuarantineLook(
            self.store,
            LibprocProcessTable(),
            run_area=str(self.run_area),
            containment=self.cleanup,
            protected=lambda _marker: frozenset(),
            logged=FixedReader(LoggedProcesses(processes, problem)),
            boot=FixedBoot("boot-1"),
        )

    def test_the_cleanup_is_given_the_logged_processes_and_the_boot_that_runs_now(self) -> None:
        """Both are in the facts it works from."""
        entry = LoggedProcess(pid=300, start_time=5.0, boot_id="boot-1", process_id="p-1")
        self.look_with((entry,), None).look(RUN_ID)
        self.assertEqual(self.seen[0].logged, (entry,), msg="the logged processes")
        self.assertEqual(self.seen[0].boot_id, "boot-1", msg="the running boot")

    def test_a_log_that_could_not_be_read_whole_is_a_note_of_the_result(self) -> None:
        """The caller is told; the log adds what was read and nothing more."""
        found = self.look_with((), "run.log line 3 is not a record").look(RUN_ID)
        self.assertEqual(
            found.notes,
            ("the work log of the run could not be read whole: run.log line 3 is not a record",),
            msg="the gap is said",
        )

    def test_a_record_the_cleanup_could_not_write_is_a_note_of_the_result(self) -> None:
        """The run is settled, but the records that were lost are not lost silently."""
        self.answer = CleanupResult(
            CleanupVerdict.OBSERVED_EMPTY, 1, (), (), (), frozenset(), log_faults=("log is full",)
        )
        found = self.look().look(RUN_ID)
        self.assertEqual(
            found.notes,
            ("a record of the cleanup could not be written: log is full",),
            msg="the lost record is said",
        )

    def test_without_a_reader_the_facts_carry_no_logged_processes(self) -> None:
        """The layer is simply absent."""
        self.look().look(RUN_ID)
        self.assertEqual((self.seen[0].logged, self.seen[0].boot_id), ((), None), msg="empty")
