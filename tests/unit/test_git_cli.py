"""Tests of the Git wrapper: every call is one process the starter owns."""

import unittest

from agents_dispatcher.adapters.system.git_cli import GitCli
from agents_dispatcher.application.errors import ProcessStartError, WorkspaceError
from agents_dispatcher.application.ports import ProcessResult
from tests.support.process_kit import SpyStarter


class GitCliTests(unittest.TestCase):
    """What the wrapper asks the starter for, and how it reports what comes back."""

    def setUp(self) -> None:
        """Wrap a starter that starts nothing."""
        self.starter = SpyStarter()
        self.git = GitCli(self.starter)

    def test_a_call_is_one_spec_with_the_hygiene_flags_the_prompt_switch_and_the_input(
        self,
    ) -> None:
        """Hooks off, no prompts, the working directory, the bytes for standard input."""
        self.git.run("/repo", "status", stdin=b"in")
        (spec,) = self.starter.specs
        self.assertEqual(spec.component, "git", msg="the component")
        self.assertEqual(spec.argv[0], "git", msg="the executable")
        self.assertEqual(spec.argv[-1], "status", msg="the arguments follow")
        self.assertIn("core.hooksPath=/dev/null", spec.argv, msg="hooks are off")
        self.assertEqual(spec.cwd, "/repo", msg="the directory")
        self.assertEqual(spec.stdin, b"in", msg="the input")
        self.assertEqual((spec.environment or {})["GIT_TERMINAL_PROMPT"], "0", msg="no prompts")
        self.assertIsNotNone(spec.timeout_s, msg="a call is bounded")

    def test_a_failing_call_raises_unless_the_caller_asked_not_to_check(self) -> None:
        """The first line of Git's complaint reaches the error."""
        self.starter.result = ProcessResult(128, b"", b"fatal: not a repository\nmore")
        with self.assertRaises(WorkspaceError, msg="checked") as raised:
            self.git.run("/repo", "log")
        self.assertIn("fatal: not a repository", str(raised.exception), msg="the complaint")
        self.assertEqual(self.git.run("/repo", "log", check=False).returncode, 128, msg="unchecked")

    def test_a_process_that_cannot_run_is_a_workspace_error(self) -> None:
        """A start failure or a timeout names the command."""
        self.starter.failure = ProcessStartError("git could not be started")
        with self.assertRaises(WorkspaceError, msg="mapped"):
            self.git.run("/repo", "log")


if __name__ == "__main__":
    unittest.main()
