"""A process the work log names is ended only when its whole identity matches (real processes)."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agents_dispatcher.adapters.system.process_table import LibprocProcessTable
from agents_dispatcher.adapters.system.protection import never_signalled
from agents_dispatcher.domain.attribution import LoggedProcess, RunFacts, Source
from agents_dispatcher.domain.process import ProcessKey
from tests.support.cleanup_observer import SpyCleanupObserver
from tests.support.confinement_kit import real_cleanup
from tests.support.hard_timeout import HardTimeoutCase
from tests.support.narrow import present
from tests.support.start_times import start_time_of

BOOT = "6d1c0e5a-0000-4000-8000-0000000000b1"
PROCESS_ID = "6d1c0e5a-0000-4000-8000-0000000000c1"
RUN = "6d1c0e5a-0000-4000-8000-000000000001"


class LoggedLayerProcessTests(HardTimeoutCase):
    """A real process outside the run's group, with no marker and no file in the run's folder."""

    def setUp(self) -> None:
        """Start a process that carries a process id and nothing else of the run."""
        super().setUp()
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.sandbox = str(Path(scratch.name).resolve())
        self.table = LibprocProcessTable()
        self.child = self.spawn(PROCESS_ID)

    def spawn(self, process_id: str) -> subprocess.Popen[bytes]:
        """Start a sleeper in its own session with `process_id` in its environment."""
        child = subprocess.Popen(
            [sys.executable, "-B", "-c", "import time; time.sleep(120)"],
            env={"PATH": os.environ["PATH"], "AGENTSD_PROCESS_ID": process_id},
            start_new_session=True,
            cwd="/",
        )
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        return child

    def facts(self, entry: LoggedProcess) -> RunFacts:
        """Build the facts of a run whose log names `entry` and whose own group is long gone."""
        return RunFacts(
            marker=RUN,
            shim=ProcessKey(2**22, 1.0),
            group=-1,
            roots=(self.sandbox,),
            remembered=frozenset(),
            protected_pids=never_signalled(self.table),
            protected_keys=frozenset(),
            path_until=None,
            logged=(entry,),
            boot_id=BOOT,
        )

    def entry_for(
        self, child: subprocess.Popen[bytes], *, process_id: str = PROCESS_ID
    ) -> LoggedProcess:
        """Return the identity the log would hold for `child`."""
        start = present(start_time_of(self.table, child.pid))
        return LoggedProcess(pid=child.pid, start_time=start, boot_id=BOOT, process_id=process_id)

    def test_a_logged_process_whose_identity_matches_is_ended(self) -> None:
        """No group, no marker, no path: the log is the only reason, and it is enough."""
        observer = SpyCleanupObserver()
        result = real_cleanup(self.table, observer=observer).run(
            self.facts(self.entry_for(self.child))
        )
        self.assertLess(self.child.wait(timeout=10), 0, msg="the process ended by a signal")
        self.assertEqual(
            [item.pid for item in result.killed], [self.child.pid], msg="it was killed"
        )
        sources = {source for _m, _r, sighting in observer.sightings for source in sighting.sources}
        self.assertEqual(sources, {Source.LOGGED.value.lower()}, msg="reported as logged only")

    def test_a_logged_process_whose_process_id_differs_is_left_alone(self) -> None:
        """The pid and the start time match, the environment names another process."""
        observer = SpyCleanupObserver()
        entry = self.entry_for(self.child, process_id="someone-else")
        result = real_cleanup(self.table, observer=observer).run(self.facts(entry))
        self.assertIsNone(self.child.poll(), msg="the process is still alive")
        self.assertEqual(result.killed, (), msg="nothing was killed")
        self.assertEqual(
            [refusal.reason for _marker, refusal in observer.refusals],
            ["the process id differs"],
            msg="and the refusal is reported",
        )


if __name__ == "__main__":
    unittest.main()
