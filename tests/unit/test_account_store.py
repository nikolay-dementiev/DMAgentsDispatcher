"""The store of the real account notes that the account was seen."""

import ast
import contextlib
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from agents_dispatcher.composition.account_store import open_account_store
from agents_dispatcher.composition.retention import apply_account_retention
from agents_dispatcher.composition.wiring import STORE_FILE, load_account_settings

COMPOSITION = Path(__file__).resolve().parents[2] / "src" / "agents_dispatcher" / "composition"


class Records:
    """A record writer that keeps what it is given."""

    def __init__(self) -> None:
        """Start empty."""
        self.actions: list[str] = []

    def write(self, *parts: object, **_: object) -> None:
        """Keep the name of the action, the fourth part of a record."""
        self.actions.append(str(parts[3]))


class AccountStoreTests(unittest.TestCase):
    """A temporary home with the shipped settings."""

    def setUp(self) -> None:
        """Load the settings of an empty home."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.settings = load_account_settings(directory.name)

    def test_a_sighting_holds_this_machines_clocks_and_boot(self) -> None:
        """One row for two visits close together."""
        store = open_account_store(self.settings)
        store.note_seen()
        store.note_seen()
        (sighting,) = store.sightings()
        self.assertIsNotNone(sighting.boot_id, msg="the boot of this machine")
        self.assertGreater(sighting.continuous_s, 0.0, msg="the continuous clock")

    def test_the_pass_at_a_start_notes_the_account(self) -> None:
        """`start`, `run` and the MCP server go through this pass."""
        apply_account_retention(self.settings, Records())
        self.assertEqual(len(open_account_store(self.settings).sightings()), 1, msg="noted")

    def test_a_note_that_cannot_be_written_is_recorded_and_stops_nothing(self) -> None:
        """A folder where the store file belongs."""
        (Path(self.settings.store_path) / STORE_FILE).mkdir(parents=True)
        records = Records()
        apply_account_retention(self.settings, records)
        self.assertIn("retention.sighting_failed", records.actions, msg="told")

    def test_a_pass_that_cannot_read_the_store_says_why(self) -> None:
        """Else no log is ever removed and nothing tells why."""
        (Path(self.settings.store_path) / STORE_FILE).mkdir(parents=True)
        records = Records()
        apply_account_retention(self.settings, records)
        self.assertIn("retention.sightings_unreadable", records.actions, msg="the ages")
        self.assertIn("retention.runs_unreadable", records.actions, msg="the held runs")

    def test_an_old_log_file_stays_until_the_account_was_seen_long_enough(self) -> None:
        """A wall clock alone removes nothing."""
        folder = Path(self.settings.logging_directory)
        folder.mkdir(parents=True)
        old = folder / "agentsd-2000-01-01.log"
        old.write_text("record\n", encoding="utf-8")
        os.utime(old, (946_684_800.0, 946_684_800.0))
        apply_account_retention(self.settings, Records())
        self.assertTrue(old.exists(), msg="kept")

    def test_a_table_of_log_files_that_cannot_be_read_keeps_every_file(self) -> None:
        """Old by the wall clock and seen long ago changes nothing."""
        store = open_account_store(self.settings)
        store.note_seen()
        database = sqlite3.connect(Path(self.settings.store_path) / STORE_FILE)
        with contextlib.closing(database) as connection:
            connection.execute("DROP TABLE log_seen")
        folder = Path(self.settings.logging_directory)
        folder.mkdir(parents=True)
        old = folder / "agentsd-2000-01-01.log"
        old.write_text("record\n", encoding="utf-8")
        os.utime(old, (946_684_800.0, 946_684_800.0))
        records = Records()
        apply_account_retention(self.settings, records)
        self.assertTrue(old.exists(), msg="kept")
        self.assertIn("retention.sightings_unreadable", records.actions, msg="told")

    def test_no_other_part_of_the_composition_opens_a_store_that_ends_runs(self) -> None:
        """A store without the account clock would end a run without noting it."""
        openers: dict[str, int] = {}
        for source in COMPOSITION.glob("*.py"):
            calls = [
                node
                for node in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
                if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "SqliteRunStore"
            ]
            if calls:
                openers[source.name] = len(calls)
        self.assertEqual(
            openers,
            {"account_store.py": 1, "supervisor.py": 1},
            msg="the second one only records a fault",
        )


if __name__ == "__main__":
    unittest.main()
