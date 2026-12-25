"""Tests of what a census look may call complete, over a scripted table."""

import signal
import unittest

from agents_dispatcher.adapters.system.os_signaller import OsSignaller
from agents_dispatcher.adapters.system.process_census import ENVIRONMENT_READS, LibprocCensus
from agents_dispatcher.application.ports import SignalResult
from agents_dispatcher.domain.process import Absence, ProcessBasics, ProcessKey

MARKER_ENV = "AGENTSD_RUN_ID"


class ScriptedTable:
    """A table whose answers are set per pid by the test."""

    def __init__(self) -> None:
        """Start with nothing listed."""
        self.pids: list[int] | None = []
        self.environments: dict[int, dict[str, str] | None] = {}
        self.cwds: dict[int, str | Absence] = {}
        self.files: dict[int, tuple[str, ...] | Absence] = {}
        self.vanished_after_environment: set[int] = set()
        self.unreadable_reads: dict[int, int] = {}  # reads that fail before the environment shows
        self._environment_reads: set[int] = set()
        self.reads: list[str] = []  # the path reads that were made

    def listing(self) -> list[int] | None:
        """Return the scripted pids."""
        return self.pids

    def basics(self, pid: int) -> ProcessBasics | Absence:
        """Answer GONE for a process that vanished after its environment was tried."""
        if pid in self.vanished_after_environment and pid in self._environment_reads:
            return Absence.GONE
        if pid not in self.environments:
            return Absence.DENIED
        return ProcessBasics(pid=pid, ppid=1, pgid=pid, start_time=1000.0, descriptor_count=3)

    def environment(self, pid: int) -> dict[str, str] | None:
        """Return the scripted environment."""
        self._environment_reads.add(pid)
        if self.unreadable_reads.get(pid, 0) > 0:
            self.unreadable_reads[pid] -= 1
            return None
        return self.environments.get(pid)

    def cwd(self, pid: int) -> str | Absence:
        """Return the scripted working directory."""
        self.reads.append("cwd")
        return self.cwds.get(pid, "/")

    def open_paths(self, pid: int) -> tuple[str, ...] | Absence:
        """Return the scripted open files."""
        self.reads.append("files")
        return self.files.get(pid, ())

    def footprint(self, pid: int) -> int | None:  # noqa: ARG002 - the scripted table has none
        """Return nothing: memory is not part of these tests."""
        return None


class ProcessIdTests(unittest.TestCase):
    """What a row says about the process id of the process it shows."""

    def setUp(self) -> None:
        """Create the scripted table and the census over it."""
        super().setUp()
        self.table = ScriptedTable()
        self.census = LibprocCensus(self.table, pause=lambda _seconds: None)
        self.table.pids = [500]

    def test_the_process_id_of_the_environment_is_on_the_row(self) -> None:
        """A cleanup compares it with the id in the log."""
        self.table.environments[500] = {"AGENTSD_PROCESS_ID": "p-1"}
        (row,) = self.census.look(paths=False).rows
        self.assertEqual(row.process_id, "p-1", msg="the id")
        self.assertTrue(row.environment_read, msg="the environment was read")

    def test_a_process_without_the_variable_has_no_process_id(self) -> None:
        """Readable, and it names nothing."""
        self.table.environments[500] = {}
        (row,) = self.census.look(paths=False).rows
        self.assertIsNone(row.process_id, msg="no id")
        self.assertTrue(row.environment_read, msg="the environment was read")

    def test_an_environment_that_could_not_be_read_is_marked_so(self) -> None:
        """A process older than the run keeps its row, but its environment is not known."""
        self.table.environments[500] = {}
        self.table.unreadable_reads[500] = 99
        (row,) = self.census.look(paths=False, marker_since=2000.0).rows
        self.assertFalse(row.environment_read, msg="not known")


class WatchReadTests(unittest.TestCase):
    """What a look for the watch reads, and what it says when it could not read all."""

    def setUp(self) -> None:
        """Create the scripted table and the census over it."""
        super().setUp()
        self.table = ScriptedTable()
        self.census = LibprocCensus(self.table, pause=lambda _seconds: None)
        self.table.pids = [500]
        self.table.environments[500] = {MARKER_ENV: "run-1"}
        self.table.cwds[500] = "/state/runs/x"

    def test_an_older_process_is_listed_without_environment_and_paths(self) -> None:
        """It cannot carry the marker, and a path match on it never attributes it."""
        snapshot = self.census.look(paths=True, marker_since=2000.0, newer_only=True)
        (row,) = snapshot.rows
        self.assertEqual((row.marker, row.cwd, row.open_paths), (None, None, ()), msg="not read")
        self.assertFalse(row.environment_read, msg="not known")
        self.assertEqual(self.table.reads, [], msg="neither read was made")
        self.assertTrue(snapshot.complete, msg="nothing is missing")

    def test_a_process_started_in_the_same_instant_as_the_shim_is_not_older(self) -> None:
        """It can carry the marker, so it is read."""
        snapshot = self.census.look(paths=False, marker_since=1000.0, newer_only=True)
        (row,) = snapshot.rows
        self.assertEqual((row.marker, row.environment_read), ("run-1", True), msg="read")

    def test_a_cleanup_still_reads_the_paths_of_an_older_process(self) -> None:
        """It reports such a process in the run folder."""
        (row,) = self.census.look(paths=True, marker_since=2000.0).rows
        self.assertEqual(row.cwd, "/state/runs/x", msg="read")

    def test_what_was_refused_is_read_again_at_the_end_of_the_look(self) -> None:
        """An exec that was in progress has finished by then."""
        self.table.pids = [500, 501]
        self.table.environments[501] = {}
        self.table.unreadable_reads[500] = ENVIRONMENT_READS
        snapshot = self.census.look(paths=False, marker_since=1.0)
        self.assertEqual((snapshot.complete, snapshot.unread), (True, 0), msg="read at the end")
        self.assertEqual([row.key.pid for row in snapshot.rows], [501, 500], msg="both")

    def test_an_incomplete_look_counts_what_it_could_not_read(self) -> None:
        """The message of a lost run names it."""
        self.table.unreadable_reads[500] = 99
        snapshot = self.census.look(paths=False, marker_since=1.0)
        self.assertEqual((snapshot.complete, snapshot.unread), (False, 1), msg="one")


class CompletenessTests(unittest.TestCase):
    """When a look counts as evidence that nothing is left."""

    def setUp(self) -> None:
        """Create the scripted table and the census over it."""
        super().setUp()
        self.table = ScriptedTable()
        self.pauses: list[float] = []
        self.census = LibprocCensus(self.table, pause=self.pauses.append)

    def test_a_table_that_could_not_be_listed_is_incomplete(self) -> None:
        """No list of pids, no evidence."""
        self.table.pids = None
        snapshot = self.census.look(paths=True)
        self.assertFalse(snapshot.complete, "incomplete")
        self.assertEqual(snapshot.rows, (), "and empty")

    def test_a_process_of_another_user_is_outside_the_picture_and_harmless(self) -> None:
        """Its reads are refused for good; that must not make every look incomplete."""
        self.table.pids = [500]
        snapshot = self.census.look(paths=True)
        self.assertTrue(snapshot.complete, "still complete")
        self.assertEqual(snapshot.rows, (), "and not listed")

    def test_a_live_process_whose_environment_cannot_be_read_is_incomplete(self) -> None:
        """Its marker is unknown, so it might belong to the run."""
        self.table.pids = [600]
        self.table.environments[600] = None
        self.assertFalse(self.census.look(paths=False).complete, "incomplete")

    def test_an_environment_that_is_unreadable_only_for_an_instant_is_read_again(self) -> None:
        """A process in the middle of its exec refuses its environment for a moment."""
        self.table.pids = [610]
        self.table.environments[610] = {MARKER_ENV: "m-1"}
        self.table.unreadable_reads[610] = 2
        snapshot = self.census.look(paths=False)
        self.assertTrue(snapshot.complete, msg="the second read answered: no gap")
        self.assertEqual(snapshot.rows[0].marker, "m-1", msg="and the marker was read")
        self.assertEqual(len(self.pauses), 2, msg="one short pause per failed read")

    def test_an_environment_that_stays_unreadable_through_every_read_is_incomplete(self) -> None:
        """The retry does not weaken the rule: a process that stays unreadable is a gap."""
        self.table.pids = [620]
        self.table.environments[620] = {}
        self.table.unreadable_reads[620] = 1000
        self.assertFalse(self.census.look(paths=False).complete, msg="still a gap")

    def test_a_process_older_than_the_shim_cannot_carry_the_marker_and_is_no_gap(self) -> None:
        """Only a process started with or after the shim can have inherited the marker."""
        self.table.pids = [630]
        self.table.environments[630] = None
        snapshot = self.census.look(paths=False, marker_since=2000.0)
        self.assertTrue(snapshot.complete, msg="its environment is not needed")
        self.assertIsNone(snapshot.rows[0].marker, msg="listed without a marker")

    def test_a_process_not_older_than_the_shim_with_an_unreadable_environment_is_a_gap(
        self,
    ) -> None:
        """The same process started after the shim might carry the marker."""
        self.table.pids = [640]
        self.table.environments[640] = None
        self.assertFalse(self.census.look(paths=False, marker_since=500.0).complete, msg="a gap")

    def test_a_process_that_ended_while_being_read_is_not_a_gap(self) -> None:
        """Its environment failed because it was gone: nothing is hidden."""
        self.table.pids = [600]
        self.table.environments[600] = None
        self.table.vanished_after_environment.add(600)
        snapshot = self.census.look(paths=False)
        self.assertTrue(snapshot.complete, "complete")
        self.assertEqual(snapshot.rows, (), "and not listed")

    def test_a_system_daemon_that_refuses_its_open_files_keeps_the_look_complete(self) -> None:
        """Seen on a real machine: protected daemons of this user refuse the descriptor listing."""
        self.table.pids = [700]
        self.table.environments[700] = {}
        self.table.files[700] = Absence.DENIED
        snapshot = self.census.look(paths=True)
        self.assertTrue(snapshot.complete, "complete")
        self.assertEqual([row.key.pid for row in snapshot.rows], [700], "listed")
        self.assertEqual(snapshot.rows[0].open_paths, (), "without open files")
        self.assertTrue(snapshot.rows[0].paths_denied, "and marked as unreadable")

    def test_a_process_whose_paths_were_read_is_not_marked(self) -> None:
        """Only a refused read sets the mark."""
        self.table.pids = [710]
        self.table.environments[710] = {}
        snapshot = self.census.look(paths=True)
        self.assertFalse(snapshot.rows[0].paths_denied, "readable paths, no mark")

    def test_a_process_whose_cwd_is_refused_keeps_its_readable_open_files(self) -> None:
        """A readable part is still used."""
        self.table.pids = [720]
        self.table.environments[720] = {}
        self.table.cwds[720] = Absence.DENIED
        self.table.files[720] = ("/readable/file",)
        row = self.census.look(paths=True).rows[0]
        self.assertEqual(row.open_paths, ("/readable/file",), "the files are kept")
        self.assertTrue(row.paths_denied, "and the refused cwd is marked")

    def test_a_process_that_ended_before_its_paths_were_read_is_not_a_gap(self) -> None:
        """GONE on a path read means it left between two reads."""
        self.table.pids = [800]
        self.table.environments[800] = {MARKER_ENV: "m-1"}
        self.table.cwds[800] = Absence.GONE
        snapshot = self.census.look(paths=True)
        self.assertTrue(snapshot.complete, "complete")
        self.assertEqual(snapshot.rows, (), "and not listed")


class ReadableEverywhere:
    """A table that shows every pid as a live process started at 1000.0."""

    def basics(self, pid: int) -> ProcessBasics | Absence:
        """Return the same start time for every pid."""
        return ProcessBasics(pid=pid, ppid=1, pgid=pid, start_time=1000.0, descriptor_count=3)


class SignalGuardTests(unittest.TestCase):
    """What the signaller refuses before any signal is delivered."""

    def test_pid_zero_and_one_are_never_signalled_even_when_the_table_shows_them(self) -> None:
        """Pid 0 is our own group and pid 1 is launchd; root could otherwise reach them."""
        sent: list[tuple[int, int]] = []
        signaller = OsSignaller(
            ReadableEverywhere(), lambda pid, number: sent.append((pid, number))
        )
        for pid in (0, 1):
            result = signaller.kill(ProcessKey(pid, 1000.0))
            self.assertIs(result, SignalResult.DENIED, f"pid {pid} is refused")
        self.assertEqual(sent, [], "nothing was delivered")

    def test_a_matching_identity_is_delivered_exactly_once(self) -> None:
        """The signal goes to the pid that was named, and only then."""
        sent: list[tuple[int, int]] = []
        signaller = OsSignaller(
            ReadableEverywhere(), lambda pid, number: sent.append((pid, number))
        )
        self.assertIs(signaller.kill(ProcessKey(4321, 1000.0)), SignalResult.SENT, "sent")
        self.assertEqual(sent, [(4321, signal.SIGKILL)], "one delivery to that pid")


if __name__ == "__main__":
    unittest.main()
