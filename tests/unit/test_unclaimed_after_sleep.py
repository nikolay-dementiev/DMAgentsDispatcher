"""A run that nobody has taken over yet is judged by the time its machine was awake."""

import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

from agents_dispatcher.adapters.system.orphan_sweep import OrphanSweeper
from agents_dispatcher.adapters.system.sqlite_run_store import SCHEMA_VERSION, SqliteRunStore
from agents_dispatcher.application.ports import AcceptStamp
from agents_dispatcher.composition.account_store import open_account_store
from agents_dispatcher.composition.wiring import load_account_settings
from agents_dispatcher.domain.run import RunId, RunState
from tests.support.clock import FakeClock
from tests.support.fake_world import FakeWorld
from tests.support.run_spies import RUN_ID
from tests.unit.test_run_store_quarantine import accepted

BOUND_S = 35.0


class Boot:
    """The boot id the test says is running."""

    def __init__(self) -> None:
        """Start in the first boot."""
        self.value: str | None = "boot-1"

    def boot_id(self) -> str | None:
        """Return it."""
        return self.value


class NoOwners:
    """No supervisor holds any run."""

    def owner_alive(self, run_id: RunId) -> bool:  # noqa: ARG002 - the port's signature
        """Say so."""
        return False

    def last_alive(self, run_id: RunId) -> float | None:  # noqa: ARG002 - the port's signature
        """Know of none."""
        return None


class NoResiduals:
    """An unclaimed run has no processes to report."""

    def unreadable(self, run_id: RunId, names: tuple[str, ...]) -> None:
        """Keep nothing."""

    def held(self, run_id: RunId, names: tuple[str, ...]) -> None:
        """Keep nothing."""

    def unseen(self, run_id: RunId) -> None:
        """Keep nothing."""

    def folder_kept(self, run_id: RunId, folder: str, reason: str) -> None:
        """Keep nothing."""


class UnclaimedCase(unittest.TestCase):
    """A store that stamps what it accepts, and a sweeper over the same clocks."""

    def setUp(self) -> None:
        """Create the clock, the boot and an empty store."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = f"{directory.name}/state/runs.sqlite3"
        self.clock = FakeClock.slept()
        self.boot = Boot()

    def store(self, *, stamped: bool = True) -> SqliteRunStore:
        """Open the store; without `stamped` it writes rows as an older release did."""
        return SqliteRunStore(
            self.path,
            epoch_s=self.clock.now,
            busy_s=2.0,
            accept_stamp=(
                (lambda: AcceptStamp(self.boot.boot_id(), self.clock.awake_s()))
                if stamped
                else None
            ),
        )

    def swept(self, store: SqliteRunStore) -> bool:
        """Sweep the accepted run and say whether it was closed."""
        sweeper = OrphanSweeper(
            store,
            FakeWorld(),  # type: ignore[arg-type]  # an unclaimed run has no process to look at
            NoOwners(),
            term_grace_s=0.1,
            kill_wait_s=0.1,
            unclaimed_after_s=BOUND_S,
            run_area="/state/runs",
            containment=lambda _facts: self.fail("nothing to contain"),
            protected=lambda _marker: frozenset(),
            epoch_s=self.clock.now,
            awake=self.clock,
            notify=self.fail,
            residuals=NoResiduals(),
            boot=self.boot,
        )
        return sweeper.close_if_orphaned(RUN_ID)


class SweepTests(UnclaimedCase):
    """When an unclaimed run counts as abandoned."""

    def test_a_sleep_between_the_accept_and_the_claim_closes_nothing(self) -> None:
        """The supervisor slept too and claims after the machine wakes."""
        store = self.store()
        store.accept(accepted())
        self.clock.suspend(3600.0)
        self.clock.advance(1.0)
        self.assertFalse(self.swept(store), msg="one awake second")
        self.assertEqual(store.get(RUN_ID).state, RunState.ACCEPTED, msg="left for its supervisor")

    def test_the_bound_passed_awake_closes_it(self) -> None:
        """A starter that is gone is still noticed."""
        store = self.store()
        store.accept(accepted())
        self.clock.advance(BOUND_S + 1.0)
        self.assertTrue(self.swept(store), msg="abandoned")

    def test_a_run_of_another_boot_is_closed_without_waiting(self) -> None:
        """Neither its starter nor its supervisor can still be there."""
        store = self.store()
        store.accept(accepted())
        self.boot.value = "boot-2"
        self.clock.advance(1.0)
        self.assertTrue(self.swept(store), msg="closed at once")

    def test_without_a_boot_id_the_calendar_decides(self) -> None:
        """At the accept or now: awake times of unknown boots are not compared."""
        for at_accept, now in ((None, "boot-1"), ("boot-1", None)):
            with self.subTest(at_accept=at_accept, now=now):
                self.setUp()
                self.boot.value = at_accept
                store = self.store()
                store.accept(accepted())
                self.boot.value = now
                self.clock.advance(1.0)
                self.assertFalse(self.swept(store), msg="young")
                self.clock.suspend(BOUND_S + 1.0)
                self.assertTrue(self.swept(store), msg="by wall time")

    def test_a_row_without_a_stamp_is_judged_by_the_calendar(self) -> None:
        """Written before the store kept one."""
        store = self.store(stamped=False)
        store.accept(accepted())
        self.boot.value = "boot-2"
        self.clock.advance(1.0)
        self.assertFalse(self.swept(store), msg="young")
        self.clock.suspend(BOUND_S)
        self.assertTrue(self.swept(store), msg="old")


class StoreTests(UnclaimedCase):
    """What the store keeps."""

    def test_a_version_eight_store_gains_the_stamp_columns(self) -> None:
        """Rows stay as they are and have no stamp."""
        self.store(stamped=False).accept(accepted())
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("ALTER TABLE runs DROP COLUMN accepted_boot_id")
            connection.execute("ALTER TABLE runs DROP COLUMN accepted_awake_s")
            connection.execute("UPDATE schema_meta SET version = 8")
        store = self.store()
        self.assertIsNone(store.acceptance(RUN_ID), msg="no stamp")
        with closing(sqlite3.connect(self.path)) as connection:
            version = connection.execute("SELECT version FROM schema_meta").fetchone()
        self.assertEqual((version, SCHEMA_VERSION), ((9,), 9), msg="migrated")

    def test_the_store_of_the_account_stamps_with_the_clocks_of_this_machine(self) -> None:
        """The composition root hands both over."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings = load_account_settings(directory.name)
        self.assertTrue(Path(settings.store_path).is_relative_to(directory.name), msg="scratch")
        store = open_account_store(settings)
        before = time.monotonic()
        store.accept(accepted())
        stamp = store.acceptance(RUN_ID)
        assert stamp is not None  # noqa: S101 - narrows the type
        self.assertIsNotNone(stamp.boot_id, msg="this machine has a boot id")
        self.assertTrue(before <= stamp.awake_s <= time.monotonic(), msg="awake time")


if __name__ == "__main__":
    unittest.main()
