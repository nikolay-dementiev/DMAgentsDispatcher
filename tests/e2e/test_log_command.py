"""End-to-end tests of `agentsd log` as the installed script runs it, on real files and pipes."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from agents_dispatcher.adapters.system.work_log_files import append_line
from tests.support.reply import reply_success

# The account home is the one the password database names, and the environment is ignored, so
# the real script cannot be pointed at a scratch home: the same entry point runs with that one
# lookup replaced, in a real process with real pipes.
BOOT = (
    "import sys\n"
    "from unittest import mock\n"
    "import agents_dispatcher.composition.cli as cli\n"
    "home = sys.argv[1]\n"
    "sys.argv = ['agentsd', *sys.argv[2:]]\n"
    "with mock.patch.object(cli, 'account_home_dir', lambda: home):\n"
    "    raise SystemExit(cli.main())\n"
)

RUN = "5c7d8e9f-0a1b-4c2d-8e3f-4a5b6c7d8e9f"
DAY = "agentsd-2026-12-02.log"


def record(number: int, blob: str = "") -> str:
    """Return one synthetic record line; `number` seconds into the minute, `blob` as data."""
    return json.dumps(
        {
            "v": 1,
            "time_utc": f"2026-12-02T09:30:{number % 60:02d}.{number // 60:06d}Z",
            "time_local": f"2026-12-02T10:30:{number % 60:02d}.{number // 60:06d}+01:00",
            "kind": "action",
            "level": "info",
            "author": {"component": "cli"},
            "action": f"a{number}",
            "exec": None,
            "result": None,
            "data": {"blob": blob},
        }
    )


class LogCommandTests(unittest.TestCase):
    """The command against an account home with a log folder."""

    def setUp(self) -> None:
        """Make an account home with a log folder."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)
        self.logs = self.home / ".local" / "state" / "agents-dispatcher" / "logs"
        self.logs.mkdir(parents=True)

    def start(self, *arguments: str) -> subprocess.Popen[str]:
        """Start the real script in the account home, its output on pipes."""
        return subprocess.Popen(  # noqa: S603 - fixed argument list, no shell
            [sys.executable, "-c", BOOT, str(self.home), *arguments],
            cwd=self.home,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def run_log(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        """Run the script to the end."""
        return subprocess.run(  # noqa: S603 - fixed argument list, no shell
            [sys.executable, "-c", BOOT, str(self.home), "log", *arguments],
            cwd=self.home,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

    def test_it_prints_the_records_of_the_daily_files(self) -> None:
        """The last records, as written, oldest first."""
        (self.logs / DAY).write_text(
            "\n".join(record(number) for number in range(1, 6)) + "\n", encoding="utf-8"
        )
        result = self.run_log("--limit", "3")
        shown = reply_success(result.stdout)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            [item["action"] for item in shown["records"]], ["a3", "a4", "a5"], "the last three"
        )
        self.assertTrue(shown["truncated"], "older records exist")

    def test_a_run_with_log_files_is_shown_although_the_store_does_not_exist(self) -> None:
        """No store, no run services: the log of the run is still readable."""
        folder = self.logs / "runs" / RUN
        folder.mkdir(parents=True)
        (folder / "run.log").write_text(record(1) + "\n", encoding="utf-8")
        result = self.run_log("--run", RUN)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(reply_success(result.stdout)["source"], "run", "the run source")

    def test_a_run_nobody_knows_is_exit_21(self) -> None:
        """No log file and no store."""
        result = self.run_log("--run", RUN)
        self.assertEqual(result.returncode, 21, result.stderr)

    def test_the_command_makes_no_file_of_its_own_beyond_the_names_that_were_there(self) -> None:
        """Reading adds a record to a file that exists and no new name to the log folder."""
        (self.logs / DAY).write_text(record(1) + "\n", encoding="utf-8")
        (self.logs / "agentsd.lock").write_text("", encoding="utf-8")
        before = sorted(str(path.relative_to(self.logs)) for path in self.logs.rglob("*"))
        self.run_log()
        after = sorted(str(path.relative_to(self.logs)) for path in self.logs.rglob("*"))
        self.assertEqual(
            [name for name in after if name not in before and not name.startswith("agentsd-")],
            [],
            "no new name except a daily file for the command's own record",
        )

    def test_a_fifo_and_a_link_with_a_log_name_do_not_block_or_leak(self) -> None:
        """A named pipe and a link are skipped: the command ends and shows only the real file."""
        (self.logs / DAY).write_text(record(1) + "\n", encoding="utf-8")
        os.mkfifo(self.logs / "agentsd-2026-12-03.log")
        secret = self.home / "secret.log"
        secret.write_text(record(77) + "\n", encoding="utf-8")
        (self.logs / "agentsd-2026-12-04.log").symlink_to(secret)
        result = self.run_log("--limit", "10")
        self.assertEqual(result.returncode, 0, result.stderr)
        shown = [item["action"] for item in reply_success(result.stdout)["records"]]
        self.assertIn("a1", shown, "the real file is read")
        self.assertNotIn("a77", shown, "the link is not followed")

    def test_a_run_log_is_read_when_the_run_store_is_damaged(self) -> None:
        """A run with log files never asks the store, so a broken store changes nothing."""
        store = self.home / ".local" / "state" / "agents-dispatcher" / "runs.sqlite3"
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_bytes(b"not a database")
        folder = self.logs / "runs" / RUN
        folder.mkdir(parents=True)
        (folder / "run.log").write_text(record(1) + "\n", encoding="utf-8")
        result = self.run_log("--run", RUN)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(reply_success(result.stdout)["count"], 1, "the one record of the run")

    def test_a_writer_is_not_held_up_by_a_reader_whose_output_pipe_is_full(self) -> None:
        """Nobody reads the pipe, so the reader blocks while printing; the writer must still run."""
        blob = "x" * 2000
        (self.logs / DAY).write_text(
            "\n".join(record(number, blob) for number in range(1, 301)) + "\n", encoding="utf-8"
        )
        process = self.start("log", "--limit", "300")
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        self.addCleanup(process.stdout.close)  # type: ignore[union-attr]
        self.addCleanup(process.stderr.close)  # type: ignore[union-attr]
        time.sleep(3)
        self.assertIsNone(process.poll(), "the reader is stuck on its full pipe")
        done = threading.Event()

        def write() -> None:
            append_line(self.logs / DAY, record(999), self.logs, 10_000_000)
            done.set()

        threading.Thread(target=write, daemon=True).start()
        self.assertTrue(done.wait(15), "the writer was not held up by the stuck reader")


if __name__ == "__main__":
    unittest.main()
