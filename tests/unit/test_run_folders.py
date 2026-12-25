"""The folders that processes are attributed by come from the run area and the run id only."""

import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from agents_dispatcher.adapters.system.orphan_sweep import OrphanSweeper
from agents_dispatcher.adapters.system.process_table import LibprocProcessTable
from agents_dispatcher.adapters.system.seatbelt_profile import CLAUDE_CODE
from agents_dispatcher.application.ports import PreparedWorkspace
from tests.support.confinement_kit import real_confinement
from tests.support.run_spies import RUN_ID
from tests.unit.test_quarantine_look import LookCase

NAME = RUN_ID.sandbox_name


def plant(area: Path, what: str, target: Path) -> None:
    """Leave a link as the worktree or as the sandbox of the run, whatever was there before."""
    sandbox = area / NAME
    link = sandbox / "worktree" if what == "worktree" else sandbox
    if sandbox.is_symlink():
        sandbox.unlink()
    elif sandbox.is_dir():
        shutil.rmtree(sandbox)
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)


PLANTS = ("worktree", "sandbox")


class QuarantineLookFoldersTests(LookCase):
    """The later look at a held run."""

    def test_a_link_left_by_the_worker_does_not_widen_the_folders(self) -> None:
        """Whatever the link names is not the run's."""
        for what in PLANTS:
            with self.subTest(what=what), tempfile.TemporaryDirectory() as other:
                plant(self.run_area, what, Path(other).resolve())
                self.look().look(RUN_ID)
                sandbox = str(self.run_area / NAME)
                self.assertEqual(
                    self.seen[-1].roots, (sandbox, f"{sandbox}/worktree"), msg="literal"
                )

    def test_a_link_to_the_root_of_the_disk_does_not_take_everything(self) -> None:
        """The widest link of all."""
        plant(self.run_area, "worktree", Path("/"))
        self.look().look(RUN_ID)
        self.assertNotIn("/", self.seen[0].roots, msg="not the whole disk")


class OtherPlacesTests(unittest.TestCase):
    """The sweep of orphans and the confinement of a live run use the same folders."""

    def setUp(self) -> None:
        """Make a run area that is reached through a link."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        (root / "real").mkdir()
        (root / "linked").symlink_to(root / "real")
        self.area = root / "linked"
        self.other = root / "other"
        self.other.mkdir()
        literal = str(root / "real" / NAME)
        self.expected = (literal, f"{literal}/worktree")

    def sweep_roots(self) -> tuple[str, ...]:
        """Return the folders the orphan sweep would attribute by."""
        sweeper = OrphanSweeper.__new__(OrphanSweeper)
        sweeper._run_area = str(self.area)  # noqa: SLF001 - only what the facts read
        sweeper._table = LibprocProcessTable()  # noqa: SLF001
        sweeper._protected = lambda _marker: frozenset()  # noqa: SLF001
        run = mock.Mock(run_id=RUN_ID, pgid=None, pg_start_time=None, started_at=0.0)
        return sweeper._facts(run, time.time()).roots  # noqa: SLF001 - the one look without a kill

    def confinement_roots(self) -> tuple[str, ...]:
        """Return the folders a live run would be attributed by."""
        confinement = real_confinement(
            interpreter="/usr/bin/false",
            provider=CLAUDE_CODE,
            term_grace_s=1.0,
            kill_wait_s=1.0,
        )
        sandbox = str(self.area / NAME)
        workspace = PreparedWorkspace(
            "b" * 40, RUN_ID, sandbox, f"{sandbox}/worktree", RUN_ID.branch_name
        )
        return confinement._facts(1, 0.0, "m", workspace).roots  # noqa: SLF001 - no worker needed

    def test_neither_follows_a_link_below_the_run_area(self) -> None:
        """The run area itself is resolved; nothing below it is."""
        for what in PLANTS:
            for place in (self.sweep_roots, self.confinement_roots):
                with self.subTest(what=what, place=place.__name__):
                    plant(self.area, what, self.other)
                    self.assertEqual(place(), self.expected, msg="literal")


if __name__ == "__main__":
    unittest.main()
