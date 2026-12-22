"""The GitHub workflow keeps its rights small, its actions pinned and its commands the README's.

The workflow is read as text: the standard library has no YAML reader, and no dependency is added.
"""

import re
import tomllib
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"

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


class CiWorkflowTests(unittest.TestCase):
    """Facts about `.github/workflows/ci.yml` that a later edit must not lose."""

    def setUp(self) -> None:
        """Read the workflow once per test."""
        self.text = WORKFLOW.read_text(encoding="utf-8")
        self.jobs = jobs_of(self.text)

    def test_every_action_is_pinned_to_a_full_commit(self) -> None:
        """A tag can be moved by its owner; a commit id cannot."""
        used = re.findall(r"^\s*(?:- )?uses: (.+)$", self.text, flags=re.MULTILINE)
        self.assertEqual(set(used), PINNED_ACTIONS, msg="only the two pinned actions")
        self.assertEqual(len(used), 4, msg="both actions in both jobs")

    def test_it_runs_for_pull_requests_main_and_by_hand_without_the_target_event(self) -> None:
        """`pull_request_target` would give a fork's code the rights of the repository."""
        triggers = (
            "\non:\n  pull_request:\n  push:\n    branches: [main]\n"
            "  workflow_dispatch:\n\npermissions:\n"
        )
        self.assertIn(triggers, self.text, msg="the three triggers and no other")
        self.assertNotIn("pull_request_target", self.text, msg="never the target event")

    def test_it_can_only_read_and_keeps_no_credential(self) -> None:
        """One read permission for the whole workflow, and no token left in the checkout."""
        self.assertIn("\npermissions:\n  contents: read\n", self.text, msg="read only")
        self.assertEqual(self.text.count("permissions:"), 1, msg="no job widens the rights")
        self.assertNotRegex(self.text, r":\s*write\b", msg="no write right anywhere")
        self.assertNotIn("secrets.", self.text, msg="no secret is used")
        for name, job in self.jobs.items():
            self.assertIn("persist-credentials: false", job, msg=f"{name}: checkout keeps nothing")

    def test_uv_is_pinned_checked_and_shares_no_cache(self) -> None:
        """A cache filled by a pull request must not reach `main`; the download has a known sum."""
        self.assertEqual(sorted(self.jobs), ["lint", "tests"], msg="the jobs that are checked")
        for name, job in self.jobs.items():
            for line in (
                'version: "0.13.3"',
                'require-checksums: "true"',
                "enable-cache: false",
                "cache-python: false",
                "UV_PYTHON_PREFERENCE: only-managed",
            ):
                self.assertIn(line, job, msg=f"{name}: {line}")

    def test_the_jobs_their_systems_and_their_limits(self) -> None:
        """The names stay stable for required checks; both macOS versions are covered."""
        self.assertEqual(list(self.jobs), ["lint", "tests"], msg="two job ids")
        lint, tests = self.jobs["lint"], self.jobs["tests"]
        self.assertIn("runs-on: ubuntu-24.04\n", lint, msg="lint takes no macOS machine")
        self.assertIn("timeout-minutes: 10\n", lint, msg="lint is bounded")
        self.assertIn("name: tests (${{ matrix.python }})\n", tests, msg="one name per Python")
        self.assertIn("runs-on: ${{ matrix.runner }}\n", tests, msg="the matrix picks the image")
        self.assertIn("timeout-minutes: 30\n", tests, msg="tests are bounded")
        self.assertIn("fail-fast: false\n", tests, msg="one red version does not stop the others")
        matrix = re.findall(r'- \{python: "([\d.]+)", runner: ([\w.-]+)\}', tests)
        expected = [("3.12", "macos-26"), ("3.13", "macos-26"), ("3.14", "xcode-27")]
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

    def test_a_failing_command_fails_its_job(self) -> None:
        """One command per step under `bash -e`, with nothing that swallows an exit code."""
        self.assertIn("\ndefaults:\n  run:\n    shell: bash\n", self.text, msg="bash -eo pipefail")
        self.assertNotIn("continue-on-error", self.text, msg="no step may be ignored")
        self.assertNotRegex(self.text, r"(?m)^\s*(?:- )?if:", msg="no job or step is skipped")
        for command in commands_of(self.text):
            self.assertRegex(command, r"^[^|;&>]+$", msg=command)

    def test_the_commands_are_the_readme_commands(self) -> None:
        """One list of commands: what CI runs is what a contributor is told to run."""
        lint, tests = commands_of(self.jobs["lint"]), commands_of(self.jobs["tests"])
        self.assertEqual(lint, LINT_COMMANDS, msg="the lint job")
        self.assertEqual(tests, TEST_COMMANDS, msg="the test job")
        both = LINT_COMMANDS + TEST_COMMANDS[1:]
        self.assertEqual(sorted(readme_commands()), sorted(both), msg="the README block")

    def test_mypy_reads_the_code_as_macos_code_on_any_host(self) -> None:
        """Lint runs on Linux, where `sys.platform` branches would otherwise be skipped."""
        project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(project["tool"]["mypy"]["platform"], "darwin", msg="the platform")


if __name__ == "__main__":
    unittest.main()
