"""The command line as a real process: the shipped console entry point on a temporary account.

Owner decision 2026-11-22: the commands are also checked as a child process, so that
exit codes, standard output and standard error are seen as a caller sees them. The account is a
temporary folder; the worker is the fake `claude` of the other end-to-end tests.
"""

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agents_dispatcher.adapters.system.settings_loader import shipped_defaults_text
from agents_dispatcher.adapters.system.settings_starter import starter_text
from tests.e2e import test_walking_skeleton as skeleton
from tests.e2e.test_background_runs import BackgroundCase
from tests.support import cli_real_child
from tests.support.cli_failure import failure_of
from tests.support.reply import reply_success

ROOT = Path(__file__).resolve().parents[2]
MISSING_RUN = "0b8e5f4a-3c1d-4e2a-9b7c-1d2e3f4a5b6c"
EXIT_PENDING = 3
EXIT_STOPPED = 13
EXIT_UNKNOWN_RUN = 21
EXIT_REFUSED_ARGUMENT = 2


def child(home: str, *argv: str, timeout_s: float = 60.0) -> skeleton.Outcome:
    """Run `agentsd <argv>` as a child process whose account is `home`."""
    environment = {**os.environ, cli_real_child.HOME_ENV: home}
    done = subprocess.run(  # noqa: S603 - fixed test module, no shell
        [sys.executable, "-m", "tests.support.cli_real_child", *argv],
        capture_output=True,
        text=True,
        env=environment,
        cwd=ROOT,
        timeout=timeout_s,
        check=False,
    )
    return skeleton.Outcome(done.returncode, done.stdout, done.stderr)


class RealCliCase(BackgroundCase):
    """A temporary account whose commands run as child processes."""

    def setUp(self) -> None:
        """Keep the user settings where the shipped composition root reads them."""
        super().setUp()
        self.settings_file = self.home / ".config" / "agents-dispatcher" / "settings.toml"
        self.settings_file.parent.mkdir(parents=True)
        self.settings()
        self.install_held_worker()

    def run_cli(self, *argv: str) -> skeleton.Outcome:
        """Run one command as a child process against the temporary account."""
        return child(str(self.home), *argv)

    def start_run(self) -> str:
        """Start the test task and return its run id."""
        outcome = self.run_cli(
            "start", "--repo", str(self.repo), "--task", skeleton.TASK, "--task-type", "implement"
        )
        self.assertEqual(outcome.code, 0, msg=f"the run starts: {outcome.stderr}")
        self.assertEqual(set(reply_success(outcome.stdout)), {"run_id", "state"}, msg="one object")
        return str(reply_success(outcome.stdout)["run_id"])

    def supervisor_gone(self, run_id: str) -> None:
        """Wait until the run's supervisor has exited, so the account can be removed."""
        self.until(
            lambda: not reply_success(self.run_cli("status", run_id).stdout)["owner_alive"],
            "the supervisor to exit",
        )


class ActionRecordTests(RealCliCase):
    """The commands leave their trace in the account's work log."""

    def records(self) -> list[dict[str, object]]:
        """Return every record of the account's daily files."""
        folder = Path(self.settings().logging_directory)
        lines = [
            line
            for path in sorted(folder.glob("agentsd-*.log"))
            for line in path.read_text(encoding="utf-8").splitlines()
        ]
        return [json.loads(line) for line in lines]

    def test_a_start_and_a_status_are_recorded_by_the_cli_with_its_caller(self) -> None:
        """The command, the run, the exit code and who called."""
        run_id = self.start_run()
        self.running(run_id)
        self.run_cli("status", run_id)
        actions = [r for r in self.records() if r["action"] == "cli.command"]
        commands = [(r["data"]["command"], r["data"]["exit_code"]) for r in actions]  # type: ignore[index]
        self.assertIn(("start", 0), commands, msg="the start is recorded")
        self.assertIn(("status", 0), commands, msg="the status is recorded")
        self.assertEqual(
            {r["author"]["caller"] for r in actions},  # type: ignore[index]
            {"cli"},
            msg="the caller is the command line",
        )
        self.assertNotIn(skeleton.TASK, json.dumps(self.records()), msg="no brief in any record")
        self.run_cli("stop", run_id, "--reason", "done with the test")
        self.supervisor_gone(run_id)


class RunLifecycleTests(RealCliCase):
    """start, status, wait, stop and report, each seen from outside."""

    def test_a_run_is_started_followed_stopped_and_reported(self) -> None:
        """The exit code and the object of every step."""
        run_id = self.start_run()
        self.running(run_id)
        status = self.run_cli("status", run_id)
        self.assertEqual(status.code, 0, msg="status exits 0 for any state")
        self.assertEqual(reply_success(status.stdout)["run"]["run_id"], run_id, msg="the run")
        pending = self.run_cli("wait", run_id, "--timeout-s", "0.5")
        self.assertEqual(pending.code, EXIT_PENDING, msg="not ended yet")
        self.assertEqual(reply_success(pending.stdout)["completion"], "PENDING", msg="pending")
        stopped = self.run_cli("stop", run_id, "--reason", "enough")
        self.assertEqual(stopped.code, 0, msg=f"the stop is accepted: {stopped.stderr}")
        waited = self.run_cli("wait", run_id)
        self.assertEqual(waited.code, EXIT_STOPPED, msg="the run ended STOPPED")
        self.assertEqual(reply_success(waited.stdout)["completion"], "READY", msg="ready")
        report = self.run_cli("report", run_id)
        self.assertEqual(report.code, 0, msg="report exits 0 for an ended run")
        self.assertEqual(reply_success(report.stdout)["terminal_reason"], "STOPPED", msg="stopped")
        self.supervisor_gone(run_id)

    def test_status_in_text_format_prints_lines_for_a_person(self) -> None:
        """`--format text` is text on stdout, with the same exit code."""
        run_id = self.start_run()
        self.running(run_id)
        text = self.run_cli("status", "--format", "text", run_id)
        self.assertEqual(text.code, 0, msg="the exit code is the same")
        self.assertTrue(text.stdout.startswith(f"run {run_id} is "), msg="the headline")
        self.run_cli("stop", run_id, "--reason", "done with the test")
        self.supervisor_gone(run_id)


class FailureTests(RealCliCase):
    """Failures: the object on stdout, the line on stderr, the exit code."""

    def test_an_unknown_run_exits_twenty_one_with_its_object(self) -> None:
        """`UNKNOWN_RUN` on stdout, and the stderr line is kept."""
        outcome = self.run_cli("status", MISSING_RUN)
        self.assertEqual(outcome.code, EXIT_UNKNOWN_RUN, msg="unknown run")
        self.assertEqual(failure_of(outcome.stdout)["code"], "UNKNOWN_RUN", msg="the code")
        self.assertTrue(outcome.stderr.startswith("agentsd: error: "), msg="the stderr line")

    def test_a_folder_that_is_not_a_git_tree_exits_two_with_its_object(self) -> None:
        """`WORKSPACE_NOT_GIT` on stdout."""
        with tempfile.TemporaryDirectory() as folder:
            outcome = self.run_cli(
                "start", "--repo", folder, "--task", skeleton.TASK, "--task-type", "implement"
            )
        self.assertEqual(outcome.code, EXIT_REFUSED_ARGUMENT, msg="invalid input")
        self.assertEqual(failure_of(outcome.stdout)["code"], "WORKSPACE_NOT_GIT", msg="the code")
        self.assertIn("WORKSPACE_NOT_GIT", outcome.stderr, msg="the stderr line names it")


class ConfigShowTests(RealCliCase):
    """`config show` as a caller sees it: the account's own file, merged over the defaults."""

    def tree(self) -> set[str]:
        """Return every path of the temporary account, so a test can see what a command made."""
        return {str(path) for path in self.root.rglob("*") if "runs.sqlite3" not in path.name}

    def test_every_value_names_its_source(self) -> None:
        """The account's keys are the user's, every other key is a default."""
        outcome = self.run_cli("config", "show", "--effective", "--explain")
        self.assertEqual(outcome.code, 0, msg=f"a read succeeds: {outcome.stderr}")
        shown = reply_success(outcome.stdout)
        sources = {item["key"]: item["source"] for item in shown["values"]}
        self.assertEqual(sources["watchdog.scan_s"], "user", msg="written in the account's file")
        self.assertEqual(sources["watchdog.hard_s"], "default", msg="never written")
        self.assertEqual(
            shown["settings_file"],
            {"path": str(self.settings_file), "exists": True},
            msg="the file that was read",
        )

    def test_it_changes_nothing_on_disk_and_starts_nothing(self) -> None:
        """Only the work-log folder and the daily file with its record are new; no store."""
        before = self.tree()
        self.run_cli("config", "show", "--effective", "--explain")
        added = self.tree() - before
        logs = self.root / "state" / "logs"
        self.assertEqual(
            {Path(item).relative_to(self.root).as_posix() for item in added},
            {
                "state",
                "state/logs",
                "state/logs/agentsd.lock",
                *{f"state/logs/{p.name}" for p in logs.glob("agentsd-*.log")},
            },
            msg="the only new paths are the work-log folder and its daily file",
        )
        self.assertEqual(len(list(logs.glob("agentsd-*.log"))), 1, msg="one daily file")
        self.assertFalse((self.root / "state" / "runs.sqlite3").exists(), msg="no run store")
        self.assertFalse((self.root / "state" / "runs").exists(), msg="no run folder")

    def test_an_account_without_a_file_has_no_user_values(self) -> None:
        """Absent is not an error; the object says so."""
        self.settings_file.unlink()
        outcome = self.run_cli("config", "show")
        shown = reply_success(outcome.stdout)
        self.assertEqual(outcome.code, 0, msg="nothing is wrong")
        self.assertEqual(shown["values"], [], msg="no user values")
        self.assertFalse(shown["settings_file"]["exists"], msg="the file is absent")

    def test_a_file_a_run_would_refuse_is_refused_with_its_code(self) -> None:
        """A typo in a key is named, and the exit code is 2."""
        self.settings_file.write_text("[watchdog]\nscan_typo = 1\n", encoding="utf-8")
        outcome = self.run_cli("config", "show")
        self.assertEqual(outcome.code, EXIT_REFUSED_ARGUMENT, msg="invalid input")
        self.assertEqual(failure_of(outcome.stdout)["code"], "INVALID_SETTINGS", msg="the code")
        self.assertIn("scan_typo", outcome.stderr, msg="the key is named")

    def test_text_format_keeps_the_exit_code(self) -> None:
        """The same answer for a person."""
        outcome = self.run_cli("config", "show", "--effective", "--format", "text")
        self.assertEqual(outcome.code, 0, msg="the exit code is the same")
        self.assertIn("watchdog.scan_s", outcome.stdout, msg="the key is shown")


# A worker that runs until it is stopped: a test that stops the run must not race a worker that
# would end by itself while the test spawns other child processes.
UNTIL_STOPPED = "sleep 600\n" + skeleton.success_json("never reached")


class ListTests(RealCliCase):
    """`list` as a caller sees it: the account's runs, read without touching the store."""

    def setUp(self) -> None:
        """Replace the short-lived worker by one that lives until the test stops it."""
        super().setUp()
        self.install(UNTIL_STOPPED)

    def store_file(self) -> Path:
        """Return the run store's file of the temporary account."""
        return self.root / "state" / "runs.sqlite3"

    def test_an_account_that_never_ran_anything_lists_nothing_and_creates_nothing(self) -> None:
        """No state folder is made by asking what runs exist."""
        before = {str(path) for path in self.root.rglob("*")}
        outcome = self.run_cli("list")
        added = {str(path) for path in self.root.rglob("*")} - before
        self.assertEqual(
            {
                Path(item).relative_to(self.root).as_posix()
                for item in added
                if "agentsd-" not in item
            },
            {"state", "state/logs", "state/logs/agentsd.lock"},
            msg="only the work-log folder is new, besides its daily file and lock file",
        )
        self.assertFalse(self.store_file().exists(), msg="no run store was made")
        self.assertEqual(outcome.code, 0, msg=f"an empty list is not a failure: {outcome.stderr}")
        shown = reply_success(outcome.stdout)
        self.assertEqual((shown["runs"], shown["count"]), ([], 0), msg="no runs")

    def test_a_started_run_is_listed_and_the_filters_narrow_the_list(self) -> None:
        """The id `start` printed is found again; a filter that does not match hides it."""
        run_id = self.start_run()
        self.running(run_id)
        listed = reply_success(self.run_cli("list").stdout)
        self.assertEqual(
            [run["run_id"] for run in listed["runs"]], [run_id], msg="the run is in the list"
        )
        self.assertEqual(listed["runs"][0]["provider"], "anthropic", msg="its provider")
        self.assertEqual(listed["limit"], 20, msg="the shipped default limit")
        for narrowing in (["--state", "TERMINAL"], ["--provider", "openai"], ["--task", "review"]):
            with self.subTest(filter=narrowing):
                shown = reply_success(self.run_cli("list", *narrowing).stdout)
                self.assertEqual(shown["runs"], [], msg="nothing matches")
        both = self.run_cli("list", "--provider", "anthropic", "--task", "implement")
        matching = reply_success(both.stdout)
        self.assertEqual(matching["count"], 1, msg="both filters match the run")
        still = reply_success(self.run_cli("list").stdout)["runs"][0]["state"]
        self.assertEqual(still, "RUNNING", msg="the worker has not ended on its own before stop")
        self.run_cli("stop", run_id, "--reason", "done with the test")
        self.supervisor_gone(run_id)
        ended = reply_success(self.run_cli("list", "--state", "TERMINAL").stdout)
        self.assertEqual(ended["runs"][0]["reason"], "STOPPED", msg="the end is listed")

    def test_listing_leaves_the_store_file_as_it_was(self) -> None:
        """Same bytes and modification time after a list."""
        run_id = self.start_run()
        self.running(run_id)
        self.run_cli("stop", run_id, "--reason", "done with the test")
        self.supervisor_gone(run_id)
        file = self.store_file()
        before = (file.read_bytes(), file.stat().st_mtime_ns)
        self.run_cli("list")
        self.assertEqual((file.read_bytes(), file.stat().st_mtime_ns), before, msg="read only")

    def test_a_limit_outside_the_settings_is_refused_with_exit_2(self) -> None:
        """Zero and one above the shipped maximum."""
        for limit in ("0", "201"):
            with self.subTest(limit=limit):
                outcome = self.run_cli("list", "--limit", limit)
                self.assertEqual(outcome.code, EXIT_REFUSED_ARGUMENT, msg="invalid input")
                self.assertEqual(
                    failure_of(outcome.stdout)["code"], "INVALID_ARGUMENT", msg="the code"
                )


class ConfigInitTests(RealCliCase):
    """`config init` on an account that has no `.config` yet, as a caller sees it."""

    def setUp(self) -> None:
        """Use a second, empty account: no `.config` and no settings file."""
        super().setUp()
        self.fresh = self.root / "fresh"
        self.fresh.mkdir()
        self.file = self.fresh / ".config" / "agents-dispatcher" / "settings.toml"

    def init(self) -> skeleton.Outcome:
        """Run `config init` against the fresh account."""
        return child(str(self.fresh), "config", "init")

    def test_it_creates_the_owner_only_commented_file_and_the_folders_it_needs(self) -> None:
        """The file is the starter, readable by the owner only, in folders made 0700."""
        outcome = self.init()
        self.assertEqual(outcome.code, 0, msg=f"created: {outcome.stderr}")
        self.assertEqual(
            reply_success(outcome.stdout), {"path": str(self.file), "created": True}, msg="object"
        )
        self.assertEqual(
            self.file.read_text(encoding="utf-8"), starter_text(shipped_defaults_text())
        )
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600, msg="owner only")
        for folder in (self.file.parent, self.file.parent.parent):
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700, msg=f"{folder.name} 0700")

    def test_the_file_it_made_is_valid_settings_that_change_nothing(self) -> None:
        """`config show` reads it and finds no value of the account's own."""
        self.init()
        shown = reply_success(child(str(self.fresh), "config", "show", "--effective").stdout)
        self.assertEqual(shown["settings_file"]["exists"], True, msg="the file is there")
        self.assertNotEqual(shown["values"], [], msg="the effective values are the defaults")
        own = reply_success(child(str(self.fresh), "config", "show").stdout)
        self.assertEqual(own["values"], [], msg="the file sets no value")

    def test_a_second_run_fails_names_the_file_and_leaves_it_untouched(self) -> None:
        """No overwrite: the bytes and the modification time are the same."""
        self.init()
        before = self.file.stat()
        self.file.write_text(self.file.read_text(encoding="utf-8") + "# mine\n", encoding="utf-8")
        edited = self.file.read_bytes()
        mtime = self.file.stat().st_mtime_ns
        outcome = self.init()
        self.assertEqual(outcome.code, 1, msg="a failure")
        self.assertEqual(failure_of(outcome.stdout)["code"], "SETTINGS_FILE_EXISTS", msg="code")
        self.assertIn(str(self.file), outcome.stderr, msg="the path is named")
        self.assertEqual(self.file.read_bytes(), edited, msg="the edited file is as it was")
        self.assertEqual(self.file.stat().st_mtime_ns, mtime, msg="not touched")
        self.assertEqual(before.st_ino, self.file.stat().st_ino, msg="the same file")

    def test_a_file_that_exists_already_is_never_replaced(self) -> None:
        """A file the person wrote first stays."""
        self.file.parent.mkdir(parents=True)
        self.file.write_text('[watchdog]\nscan_s = "3"\n', encoding="utf-8")
        outcome = self.init()
        self.assertEqual(outcome.code, 1, msg="a failure")
        self.assertEqual(
            self.file.read_text(encoding="utf-8"), '[watchdog]\nscan_s = "3"\n', msg="kept"
        )


class ChildSafeguardTests(unittest.TestCase):
    """The child cannot reach the real account."""

    def test_a_home_outside_the_temporary_folder_is_refused(self) -> None:
        """Exit 70 before anything is read."""
        outcome = child("/usr/local/nowhere", "status", MISSING_RUN)
        self.assertEqual(outcome.code, cli_real_child.EXIT_REFUSED, msg="refused")
        self.assertEqual(outcome.stdout, "", msg="nothing was printed on stdout")
        self.assertIn("must be a folder under", outcome.stderr, msg="the reason is given")

    def test_the_lookup_is_replaced_in_every_module_that_reads_it(self) -> None:
        """The modules the child patches are the modules whose source names the lookup."""
        named = sorted(
            f"agents_dispatcher.composition.{path.stem}"
            for path in (ROOT / "src" / "agents_dispatcher" / "composition").glob("*.py")
            if f"{cli_real_child.LOOKUP}()" in path.read_text(encoding="utf-8")
        )
        with tempfile.TemporaryDirectory() as folder:
            code = (
                "import json; from tests.support import cli_real_child as c; "
                f"print(json.dumps(c.patch_account_home({folder!r})))"
            )
            done = subprocess.run(  # noqa: S603 - fixed test code, no shell
                [sys.executable, "-c", code],
                capture_output=True,
                text=True,
                cwd=ROOT,
                check=False,
            )
        self.assertEqual(done.returncode, 0, msg=done.stderr)
        self.assertEqual(json.loads(done.stdout), named, msg="every reader is patched")


if __name__ == "__main__":
    unittest.main()
