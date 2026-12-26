"""A supervisor runs a task only when the brief it read is the task the run stored.

The brief reaches the supervisor on a pipe. A caller that is interrupted or killed while writing it
leaves a prefix behind, and the supervisor must never run that prefix as if it were the task.
"""

import json
import os
import subprocess
import sys
import textwrap
import time
import unittest
import uuid
from unittest import mock

from agents_dispatcher.adapters.system.detached_launcher import (
    DetachedLauncherConfig,
    DetachedSupervisorLauncher,
)
from agents_dispatcher.adapters.system.settings_loader import load_settings, shipped_defaults_text
from agents_dispatcher.adapters.system.thread_warnings import ThreadWarnings
from agents_dispatcher.application.errors import LaunchLostError, StartFailedAfterAcceptError
from agents_dispatcher.application.ports import AcceptedRun
from agents_dispatcher.composition.cli import build_services
from agents_dispatcher.domain.run import Limits, RunId, RunState, TaskSpec, TerminalReason
from tests.e2e.test_supervisor import (
    BOOTSTRAP_RELATIVE,
    SRC,
    TASK,
    SupervisorCase,
)
from tests.support.git_repo import git
from tests.support.process_kit import plain_starter
from tests.support.routing import ROUTING
from tests.support.supervisors import EXIT_LIMIT_S, describe_supervisors, wait_for_supervisors

REFUSAL_CORE = "differs from the stored task"
# The shipped default of `security.input_bytes`; a task of exactly this size is a legal task.
INPUT_BYTES = 1048576
PIPE_BUFFER_BYTES = 65536

# Writes half of a brief to a real supervisor and then waits to be killed: a caller that died
# while handing the brief over. The supervisor leads its own session, as the launcher makes it.
HALF_WRITER = textwrap.dedent(
    """
    import json, subprocess, sys, time
    argv, env, half = json.loads(sys.argv[1]), json.loads(sys.argv[2]), sys.argv[3]
    child = subprocess.Popen(argv, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
                             cwd="/", start_new_session=True)
    child.stdin.write(half.encode("utf-8"))
    child.stdin.flush()
    print(child.pid, flush=True)
    time.sleep(60)
    """
)


def refusal(received: int, stored: int) -> str:
    """Return the fault a supervisor records when its brief is not the stored task."""
    return (
        f"the brief the supervisor received {REFUSAL_CORE} "
        f"({received} bytes received, {stored} bytes stored); the run was not started"
    )


class RefusalTests(SupervisorCase):
    """A brief that is not the stored task is refused before anything is claimed or built."""

    def assert_refused(self, brief: str, task: str = TASK) -> None:
        """Run the supervisor on this brief and check the refusal and its absence of effects.

        The run the supervisor is given stores `task`; the default is the task of the fixture.
        """
        if task != TASK:
            self.run_id = RunId(str(uuid.uuid4()))
            self.store.accept(
                AcceptedRun(self.run_id, str(self.repo), task, Limits(120.0, 2 * 1024**3), ROUTING)
            )
        done = self.run_supervisor(brief=brief)
        self.assertNotEqual(done.returncode, 0, msg="a refusal is an error exit")
        stored = self.store.get(self.run_id)
        expected = refusal(len(brief.encode("utf-8")), len(task.encode("utf-8")))
        self.assertEqual(stored.fault, expected, msg="the fault names the two sizes")
        self.assertNotIn(task, str(stored.fault), msg="the stored task is never in the fault")
        self.assertEqual(stored.state, RunState.ACCEPTED, msg="the run was not claimed")
        self.assertIn(REFUSAL_CORE, self.log_text(), msg="the log says why")
        self.assertNotIn(task, self.log_text(), msg="the task is never in the log")
        self.assertEqual(git(self.repo, "branch", "--list", "agentsd-run-*"), "", msg="no work")
        self.assertEqual(
            len(git(self.repo, "worktree", "list").splitlines()), 1, msg="no worktree was made"
        )

    def test_a_brief_shorter_than_the_stored_task_is_refused(self) -> None:
        """The prefix a cut-off hand-over leaves is not run."""
        self.assert_refused(TASK[:9])

    def test_a_brief_of_the_same_size_but_other_content_is_refused(self) -> None:
        """The check compares the text, not its length or its start."""
        other = TASK[:-1] + "!"
        self.assertEqual(len(other), len(TASK), msg="the test brief has the stored size")
        self.assert_refused(other)

    def test_the_sizes_are_utf8_bytes_not_characters(self) -> None:
        """Both sizes differ from their character counts: a non-ASCII task, a cut at a character."""
        task = "na\u00efve \u65e5\u672c \U0001f600 end"
        cut = "na\u00efve \u65e5"
        self.assertNotEqual(len(cut), len(cut.encode("utf-8")), msg="the brief is non-ASCII")
        self.assertNotEqual(len(task), len(task.encode("utf-8")), msg="the task is non-ASCII")
        self.assertTrue(task.startswith(cut), msg="the brief is a prefix cut at a character")
        self.assert_refused(cut, task)

    def test_a_brief_that_differs_only_in_trailing_whitespace_is_refused(self) -> None:
        """Equality is exact: no trimming, no normalising."""
        self.assert_refused(TASK + "\n")

    def test_an_empty_brief_is_refused(self) -> None:
        """The shortest prefix of all."""
        self.assert_refused("")


class LostRunTests(SupervisorCase):
    """The caller of `start` is told, and the run ends LAUNCH_LOST, when the supervisor refuses."""

    def test_a_cut_brief_ends_the_run_lost_with_the_refusal_as_the_note(self) -> None:
        """Real `start`, real store, real launcher and real supervisor; only the brief is cut."""
        text = self.settings_file.read_text(encoding="utf-8")
        self.settings_file.write_text(
            text.replace("[watchdog]\n", '[watchdog]\nstartup_s = "20"\n'), encoding="utf-8"
        )
        settings = load_settings(
            defaults_text=shipped_defaults_text(),
            user_text=self.settings_file.read_text(encoding="utf-8"),
            account_home=str(self.home),
        )
        services = build_services(
            settings,
            account_home=str(self.home),
            account_user="example",
            interpreter=sys.executable,
            path=f"{self.bin}:/usr/bin:/bin",
            user_settings=str(self.settings_file),
            warnings=ThreadWarnings(),
        )
        original = DetachedSupervisorLauncher.launch
        cut = TASK[:9]

        def launch_a_cut_brief(
            launcher: DetachedSupervisorLauncher, run_id: RunId, brief: str
        ) -> None:
            original(launcher, run_id, brief[: len(cut)])

        with (
            mock.patch.object(DetachedSupervisorLauncher, "launch", launch_a_cut_brief),
            self.assertRaises(StartFailedAfterAcceptError) as caught,
        ):
            services.start.start(TaskSpec(repo=str(self.repo), task=TASK))
        lost = caught.exception.cause
        self.assertIsInstance(lost, LaunchLostError, msg="the caller is told the run is lost")
        note = f"the supervisor gave up: {refusal(len(cut), len(TASK.encode('utf-8')))}"
        self.assertEqual(str(lost), note, msg="the note is the refusal, as the supervisor wrote it")
        ended = self.store.get(caught.exception.run_id)
        self.assertEqual(ended.state, RunState.TERMINAL, msg="the run ended")
        self.assertEqual(ended.terminal_reason, TerminalReason.LAUNCH_LOST, msg="lost")
        self.assertIn(note, json.loads(str(ended.report_json))["notes"], msg="in the report")


class WholeBriefTests(SupervisorCase):
    """A whole brief always compares equal to the task, whatever it contains."""

    CASES = (
        ("carriage return and line feed", "line one\r\nline two\r\n"),
        ("a lone carriage return", "a\rb\rc"),
        ("non-ASCII and outside the basic plane", "naïve \u2014 日本 \U0001f600 end"),
        ("exactly the input bound", "x" * INPUT_BYTES),
        ("one byte over the pipe buffer", "y" * (PIPE_BUFFER_BYTES + 1)),
        ("an embedded NUL", "before\x00after"),
    )

    def launcher(self) -> DetachedSupervisorLauncher:
        """Build the real launcher for the real bootstrap of this temporary account."""
        config = DetachedLauncherConfig(
            interpreter=sys.executable,
            bootstrap=str(SRC / BOOTSTRAP_RELATIVE),
            leading_args=(str(SRC),),
            account_home=str(self.home),
            account_user="example",
            path=f"{self.bin}:/usr/bin:/bin",
            store_path=f"{self.root}/state",
            user_settings=str(self.settings_file),
            write_timeout_s=30.0,
        )
        return DetachedSupervisorLauncher(config, plain_starter())

    def test_every_whole_brief_runs_as_the_task_it_is(self) -> None:
        """Through the real launcher, a real pipe and the real read of the supervisor."""
        for name, task in self.CASES:
            with self.subTest(name):
                run_id = RunId(str(uuid.uuid4()))
                self.store.accept(
                    AcceptedRun(run_id, str(self.repo), task, Limits(120.0, 2 * 1024**3), ROUTING)
                )
                self.launcher().launch(run_id, task)
                deadline = time.monotonic() + 60.0
                while self.store.get(run_id).state is not RunState.TERMINAL:
                    self.assertLess(time.monotonic(), deadline, msg="the run never ended")
                    time.sleep(0.05)
                state_file = self.root / "state" / "runs.sqlite3"
                alive = wait_for_supervisors(state_file, timeout_s=EXIT_LIMIT_S)
                told = describe_supervisors(state_file, alive)
                self.assertEqual(alive, [], msg=f"the supervisor exited{told}")
                stored = self.store.get(run_id)
                self.assertIsNone(stored.fault, msg="a whole brief is not a fault")
                self.assertEqual(
                    stored.terminal_reason, TerminalReason.COMPLETED, msg="the run was run"
                )


class DeadCallerTests(SupervisorCase):
    """A caller that dies while it writes the brief leaves a supervisor that refuses."""

    def wait_until_gone(self, pid: int) -> None:
        """Wait for the supervisor to exit; it must not linger on a refused run."""
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        self.fail(f"the supervisor {pid} is still alive after it refused the brief")

    def test_a_caller_killed_in_the_middle_of_the_brief_leaves_a_refusing_supervisor(self) -> None:
        """No launcher code runs after SIGKILL; the kernel closes the pipe on a prefix."""
        environment = {
            "HOME": str(self.home),
            "USER": "example",
            "LOGNAME": "example",
            "PATH": f"{self.bin}:/usr/bin:/bin",
        }
        half = TASK[:9]
        caller = subprocess.Popen(  # noqa: S603 - argv array of this interpreter, no shell
            [
                sys.executable,
                "-I",
                "-c",
                HALF_WRITER,
                json.dumps(self.supervisor_argv(SRC, SRC / BOOTSTRAP_RELATIVE)),
                json.dumps(environment),
                half,
            ],
            stdout=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        self.addCleanup(caller.wait)
        self.addCleanup(caller.kill)  # runs before the wait
        assert caller.stdout is not None  # noqa: S101 - narrows the type for the checker in a test
        self.addCleanup(caller.stdout.close)
        supervisor_pid = int(caller.stdout.readline())
        caller.kill()
        caller.wait(timeout=10)
        deadline = time.monotonic() + 40.0
        while self.store.get(self.run_id).fault is None:
            self.assertLess(time.monotonic(), deadline, msg="no fault was ever recorded")
            time.sleep(0.05)
        stored = self.store.get(self.run_id)
        self.assertEqual(
            stored.fault,
            refusal(len(half.encode("utf-8")), len(TASK.encode("utf-8"))),
            msg="the prefix was refused",
        )
        self.assertEqual(stored.state, RunState.ACCEPTED, msg="the run was not claimed")
        self.wait_until_gone(supervisor_pid)


if __name__ == "__main__":
    unittest.main()
