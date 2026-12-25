"""The GitHub workflows keep their rights small, its actions pinned and its commands the README's.

The workflows are read as text: the standard library has no YAML reader, and no dependency is added.
"""

import re
import tomllib
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
# Each file that tests the code, with its job ids.
JOBS = {"ci.yml": ["lint", "tests"], "macos-26.yml": ["tests"]}
# The one file with a write right; it has rules of its own.
RERUN = "rerun-lost-jobs.yml"

SYNC = "uv sync --locked"
LINT_COMMANDS = [
    SYNC,
    "uv run --locked ruff check .",
    "uv run --locked ruff format --check .",
    "uv run --locked mypy",
    "uv build",
]
TEST_COMMANDS = [SYNC, "uv run --locked python -W error -m unittest discover -s tests -t . -v"]

PINNED_ACTIONS = {
    "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1",
    "astral-sh/setup-uv@36300bab3f61b84e19f32b6bd26b7897f3c7e951 # v10.4.2",
}


def jobs_of(text: str) -> dict[str, str]:
    """Split the `jobs:` section into the text of each job, by job id."""
    _, _, section = text.partition("\njobs:\n")
    parts = re.split(r"^  ([a-z][a-z0-9-]*):\n", section, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def commands_of(job: str) -> list[str]:
    """Return the commands of a job's `run:` steps, in order."""
    return re.findall(r"^\s*(?:- )?run: (.+)$", job, flags=re.MULTILINE)


def readme_commands() -> list[str]:
    """Return the lines of the command block under the README's "Development" heading."""
    text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    _, _, section = text.partition("\n## Development\n")
    return section.split("```")[1].strip().splitlines()


def read(name: str) -> str:
    """Return the text of a workflow file."""
    return (WORKFLOWS / name).read_text(encoding="utf-8")


class WorkflowRuleTests(unittest.TestCase):
    """What every workflow file of this repository must keep."""

    def test_there_is_no_workflow_that_these_checks_do_not_read(self) -> None:
        """A new file has to be named here before it can pass."""
        found = sorted(path.name for path in WORKFLOWS.iterdir())
        self.assertEqual(found, sorted([*JOBS, RERUN]), msg="the three files")

    def test_every_action_is_pinned_to_a_full_commit(self) -> None:
        """A tag can be moved by its owner; a commit id cannot."""
        for name, jobs in JOBS.items():
            used = re.findall(r"^\s*(?:- )?uses: (.+)$", read(name), flags=re.MULTILINE)
            self.assertEqual(set(used), PINNED_ACTIONS, msg=f"{name}: only the two pinned actions")
            self.assertEqual(len(used), 2 * len(jobs), msg=f"{name}: both actions in each job")

    def test_it_can_only_read_and_keeps_no_credential(self) -> None:
        """One read permission for the whole workflow, and no token left in the checkout."""
        for name in JOBS:
            text = read(name)
            self.assertIn("\npermissions:\n  contents: read\n", text, msg=f"{name}: read only")
            self.assertEqual(text.count("permissions:"), 1, msg=f"{name}: no job widens them")
            self.assertNotRegex(text, r":\s*write\b", msg=f"{name}: no write right anywhere")
            self.assertNotIn("secrets.", text, msg=f"{name}: no secret is used")
            self.assertNotIn("pull_request_target", text, msg=f"{name}: never the target event")
            for job_id, job in jobs_of(text).items():
                self.assertIn("persist-credentials: false", job, msg=f"{name} {job_id}: keeps none")

    def test_uv_is_pinned_checked_and_shares_no_cache(self) -> None:
        """A cache filled by a pull request must not reach `main`; the download has a known sum."""
        for name, jobs in JOBS.items():
            found = jobs_of(read(name))
            self.assertEqual(list(found), jobs, msg=f"{name}: the jobs that are checked")
            for job_id, job in found.items():
                for line in (
                    'version: "0.13.3"',
                    'require-checksums: "true"',
                    "enable-cache: false",
                    "cache-python: false",
                    "UV_PYTHON_PREFERENCE: only-managed",
                ):
                    self.assertIn(line, job, msg=f"{name} {job_id}: {line}")

    def test_a_failing_command_fails_its_job(self) -> None:
        """One command per step under `bash -e`, with nothing that swallows an exit code."""
        for name in JOBS:
            text = read(name)
            self.assertIn("\ndefaults:\n  run:\n    shell: bash\n", text, msg=f"{name}: bash")
            self.assertNotIn("continue-on-error", text, msg=f"{name}: no step may be ignored")
            self.assertNotRegex(text, r"(?m)^\s*(?:- )?if:", msg=f"{name}: nothing is skipped")
            for command in commands_of(text):
                self.assertRegex(command, r"^[^|;&>]+$", msg=f"{name}: {command}")

    def test_the_commands_are_the_readme_commands(self) -> None:
        """One list of commands: what CI runs is what a contributor is told to run."""
        ci, older = jobs_of(read("ci.yml")), jobs_of(read("macos-26.yml"))
        self.assertEqual(commands_of(ci["lint"]), LINT_COMMANDS, msg="the lint job")
        self.assertEqual(commands_of(ci["tests"]), TEST_COMMANDS, msg="the test job")
        self.assertEqual(commands_of(older["tests"]), TEST_COMMANDS, msg="the same on macOS 26")
        both = LINT_COMMANDS + TEST_COMMANDS[1:]
        self.assertEqual(sorted(readme_commands()), sorted(both), msg="the README block")


class CiWorkflowTests(unittest.TestCase):
    """The merge check, `.github/workflows/ci.yml`."""

    def setUp(self) -> None:
        """Read the workflow once per test."""
        self.text = read("ci.yml")
        self.jobs = jobs_of(self.text)

    def test_it_runs_for_pull_requests_main_and_by_hand_without_the_target_event(self) -> None:
        """`pull_request_target` would give a fork's code the rights of the repository."""
        triggers = (
            "\non:\n  pull_request:\n  push:\n    branches: [main]\n"
            "  workflow_dispatch:\n\npermissions:\n"
        )
        self.assertIn(triggers, self.text, msg="the three triggers and no other")
        self.assertNotIn("pull_request_target", self.text, msg="never the target event")

    def test_the_jobs_their_systems_and_their_limits(self) -> None:
        """The names stay stable for required checks; every version runs on one image."""
        self.assertEqual(list(self.jobs), ["lint", "tests"], msg="two job ids")
        lint, tests = self.jobs["lint"], self.jobs["tests"]
        self.assertIn("runs-on: ubuntu-24.04\n", lint, msg="lint takes no macOS machine")
        self.assertIn("timeout-minutes: 10\n", lint, msg="lint is bounded")
        self.assertIn("name: tests (${{ matrix.python }})\n", tests, msg="one name per Python")
        self.assertIn("runs-on: ${{ matrix.runner }}\n", tests, msg="the matrix picks the image")
        self.assertIn("timeout-minutes: 30\n", tests, msg="tests are bounded")
        self.assertIn("fail-fast: false\n", tests, msg="one red version does not stop the others")
        matrix = re.findall(r'- \{python: "([\d.]+)", runner: ([\w.-]+)\}', tests)
        expected = [("3.12", "xcode-27"), ("3.13", "xcode-27"), ("3.14", "xcode-27")]
        self.assertEqual(matrix, expected, msg="versions and images")

    def test_a_newer_push_cancels_only_a_pull_request_run(self) -> None:
        """Runs on `main` each have their own group and are never cancelled."""
        self.assertIn(
            "group: ci-${{ github.event.pull_request.number || github.sha }}\n",
            self.text,
            msg="one group per pull request, else per commit",
        )
        self.assertIn(
            "cancel-in-progress: ${{ github.event_name == 'pull_request' }}\n",
            self.text,
            msg="only pull requests are cancelled",
        )

    def test_mypy_reads_the_code_as_macos_code_on_any_host(self) -> None:
        """Lint runs on Linux, where `sys.platform` branches would otherwise be skipped."""
        project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(project["tool"]["mypy"]["platform"], "darwin", msg="the platform")

    def test_no_job_of_the_merge_check_waits_for_a_macos_26_machine(self) -> None:
        """GitHub often gives none, and a pull request must not turn red for that."""
        runners = re.findall(r"runner: ([\w.-]+)|runs-on: (?!\$)([\w.-]+)", self.text)
        labels = {first or second for first, second in runners}
        self.assertEqual(labels, {"ubuntu-24.04", "xcode-27"}, msg="the images it asks for")


class MacOs26WorkflowTests(unittest.TestCase):
    """The check on the older system, apart from the merge check."""

    def setUp(self) -> None:
        """Read the workflow once per test."""
        self.text = read("macos-26.yml")
        self.tests = jobs_of(self.text)["tests"]

    def test_it_runs_after_a_merge_weekly_and_by_hand_only(self) -> None:
        """Never for a pull request; the minute avoids the crowded start of the hour."""
        _, _, rest = self.text.partition("\non:\n")
        triggers, _, _ = rest.partition("\npermissions:\n")
        self.assertRegex(
            triggers,
            r"^  push:\n    branches: \[main\]\n  schedule:\n"
            r'    - cron: "[1-9]\d? \d+ \* \* [0-6]"\n'
            r"  workflow_dispatch:\n$",
            msg="the three triggers and no other",
        )

    def test_the_job_its_system_and_its_limit(self) -> None:
        """One version on macOS 26; the name does not collide with a job of the merge check."""
        self.assertIn("name: tests (3.12, macOS 26)\n", self.tests, msg="its own name")
        self.assertIn("runs-on: macos-26\n", self.tests, msg="the older system")
        self.assertIn('UV_PYTHON: "3.12"\n', self.tests, msg="the oldest Python")
        self.assertIn("timeout-minutes: 30\n", self.tests, msg="bounded")

    def test_no_newer_run_cancels_it(self) -> None:
        """A machine may come late; the run that waits for it must stay."""
        self.assertNotIn("concurrency:", self.text, msg="no group, nothing is cancelled")


class RerunLostJobsWorkflowTests(unittest.TestCase):
    """`rerun-lost-jobs.yml`, which may restart runs and therefore runs nothing of anybody else."""

    def setUp(self) -> None:
        """Read the workflow once per test."""
        self.text = read(RERUN)
        self.job = jobs_of(self.text)["rerun"]

    def test_it_follows_the_two_test_workflows_and_nothing_else(self) -> None:
        """The names are the `name:` lines of the files it follows."""
        names = [re.findall(r"^name: (.+)$", read(file), flags=re.MULTILINE)[0] for file in JOBS]
        triggers = (
            f"\non:\n  workflow_run:\n    workflows: [{', '.join(names)}]\n"
            "    types: [completed]\n\npermissions:\n"
        )
        self.assertIn(triggers, self.text, msg="one trigger")

    def test_its_only_right_is_to_write_actions(self) -> None:
        """It can restart a run; it cannot read or change the code."""
        self.assertIn("\npermissions:\n  actions: write\n\n", self.text, msg="one scope")
        self.assertEqual(self.text.count("permissions:"), 1, msg="no job widens it")
        self.assertEqual(len(re.findall(r":\s*write\b", self.text)), 1, msg="no other write")
        self.assertNotIn("secrets.", self.text, msg="no secret is used")

    def test_it_takes_no_code_from_outside_the_file(self) -> None:
        """No checkout and no action: what runs is what is written here."""
        self.assertNotRegex(self.text, r"(?m)^\s*(?:- )?uses:", msg="no action, no checkout")
        self.assertEqual(list(jobs_of(self.text)), ["rerun"], msg="one job")
        steps = re.findall(r"(?m)^      - ", self.job)
        self.assertEqual(len(steps), 1, msg="one step, however it is written")

    def test_only_numbers_of_the_run_reach_the_job(self) -> None:
        """A branch name or a title is text of a stranger and must not be put into the script."""
        used = set(re.findall(r"\$\{\{\s*([^}]*?)\s*\}\}", self.text))
        self.assertEqual(
            used,
            {
                "github.token",
                "github.event.workflow_run.id",
                "github.event.workflow_run.run_attempt",
            },
            msg="the expressions",
        )
        _, _, block = self.job.partition("run: |\n")
        self.assertNotIn("${{", block, msg="nothing is pasted into the script")

    def test_it_is_short_and_starts_only_for_a_failed_run(self) -> None:
        """A passed or cancelled run takes no machine."""
        self.assertIn(
            "if: github.event.workflow_run.conclusion == 'failure'\n",
            self.job,
            msg="only after a failure",
        )
        self.assertIn("runs-on: ubuntu-24.04\n", self.job, msg="no macOS machine")
        self.assertIn("timeout-minutes: 5\n", self.job, msg="bounded")
        self.assertNotIn("continue-on-error", self.text, msg="a failure stays visible")


if __name__ == "__main__":
    unittest.main()
