"""Tests of the Claude Code worker adapter: argv, environment, brief handling and parsing.

The worker runs Claude Code with `--output-format stream-json --verbose`: one JSON event per
line, the last of type `result` (`subtype`, `is_error`, `result`, `modelUsage`). The fixture
`tests/fixtures/claude/stream_json_live.jsonl` is a capture of one real run, reduced and scrubbed
(see the README beside it); the other bodies here are built from the members that capture shows.
"""

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from agents_dispatcher.adapters.system.claude_worker import ClaudeCodeWorker
from agents_dispatcher.adapters.system.tool_streams import ClaudeToolStream
from agents_dispatcher.application.errors import LaunchError, ProcessStartError
from agents_dispatcher.application.ports import (
    EgressEndpoint,
    ExecutionOutcome,
    PreparedWorkspace,
    ProcessResult,
    WorkerInvocation,
)
from agents_dispatcher.domain.routing import TaskMode
from tests.support.fake_executable import FakeExecutable, SourceRef
from tests.support.process_kit import SpyStarter, plain_starter
from tests.support.run_spies import BASE, RUN_ID

KEPT_BYTES = 3000  # above the old fixed 2000-character cut, so the old code cannot pass
EGRESS = EgressEndpoint(host="127.0.0.1", port=40123)
INVOCATION = WorkerInvocation(model="claude-sonnet-5-5", effort="medium", mode=TaskMode.WRITE)
VERSION_SOURCE = SourceRef(
    kind="captured_output",
    cli_name="claude",
    cli_version="2.1.304",
    excerpt="2.1.304 (Claude Code)",
)
# One `modelUsage` entry as a Claude Code result carries it (field names observed in a real result
# of the CLI; the version of that capture was not recorded, 2.1.304 is the one this adapter pins).
USAGE_FIELDS = {
    "inputTokens": 0,
    "outputTokens": 0,
    "cacheReadInputTokens": 0,
    "cacheCreationInputTokens": 0,
    "webSearchRequests": 0,
    "costUSD": 0.0,
}
LIVE_CAPTURE = (
    Path(__file__).parents[1] / "fixtures" / "claude" / "stream_json_live.jsonl"
).read_text(encoding="utf-8")
SUCCESS = {
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": "Added the function.",
    "num_turns": 3,
}


class ClaudeWorkerCase(unittest.TestCase):
    """A worker over a temporary sandbox."""

    def setUp(self) -> None:
        """Create the sandbox folders the adapter fills."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.sandbox = self.root / "sandbox"
        (self.sandbox / "worktree").mkdir(parents=True)
        self.workspace = PreparedWorkspace(
            base_commit=BASE,
            run_id=RUN_ID,
            sandbox_dir=str(self.sandbox),
            worktree_dir=str(self.sandbox / "worktree"),
            branch_name=RUN_ID.branch_name,
        )
        self.worker = ClaudeCodeWorker(
            executable="/opt/tools/claude",
            home="/home/example",
            user="example",
            kept_bytes=KEPT_BYTES,
            starter=plain_starter(),
        )


class CommandTests(ClaudeWorkerCase):
    """What is started, with which arguments and environment."""

    def test_the_stream_json_events_have_a_fresh_tool_call_reader_for_each_run(self) -> None:
        """The events carry the tool uses and results, so each run gets a reader of its own."""
        first, second = self.worker.tool_stream(), self.worker.tool_stream()
        self.assertIsInstance(first, ClaudeToolStream, msg="the reader of Claude's events")
        self.assertIsNot(first, second, msg="no state is shared between two runs")

    def test_the_live_capture_yields_its_one_tool_call(self) -> None:
        """A real run listed the directory with one shell command; the reader finds exactly that."""
        reader = self.worker.tool_stream()
        assert reader is not None  # noqa: S101 - narrows the type for the checker in a test
        (call,) = reader.feed(LIVE_CAPTURE)
        self.assertEqual(
            (call.name, call.detail, call.failed),
            ("Bash", "ls -A | wc -l; ls -A", False),
            msg="the call of the capture",
        )

    def test_the_argument_array_has_the_fixed_isolation_flags(self) -> None:
        """No shell, every flag a separate element, the empty MCP config inside the sandbox."""
        command = self.worker.command("do the thing", self.workspace, EGRESS, INVOCATION)
        self.assertEqual(
            command.argv,
            (
                "/opt/tools/claude",
                "-p",
                "--safe-mode",
                "--strict-mcp-config",
                "--setting-sources",
                "",
                "--model",
                "claude-sonnet-5-5",
                "--effort",
                "medium",
                "--mcp-config",
                str(self.sandbox / "mcp-empty.json"),
                "--no-session-persistence",
                "--output-format",
                "stream-json",
                "--verbose",
                "--permission-mode",
                "bypassPermissions",
            ),
            msg="fixed argv",
        )

    def test_a_read_task_denies_the_file_editing_tools_and_keeps_the_rest_of_the_argv(self) -> None:
        """Pinned: the write argv plus one documented flag; the outer profile is the boundary."""
        write = self.worker.command("x", self.workspace, EGRESS, INVOCATION).argv
        read = self.worker.command(
            "x", self.workspace, EGRESS, replace(INVOCATION, mode=TaskMode.READ)
        ).argv
        self.assertNotIn("--disallowedTools", write, msg="a write task denies no tool")
        position = read.index("--disallowedTools")
        self.assertEqual(
            read[position : position + 2],
            ("--disallowedTools", "Edit,Write,MultiEdit,NotebookEdit"),
            msg="the editing tools",
        )
        self.assertEqual(read[:position] + read[position + 2 :], write, msg="nothing else differs")

    def test_the_model_and_effort_come_from_the_invocation_of_the_run(self) -> None:
        """A link's model and effort reach the argv; the worker holds no model of its own."""
        command = self.worker.command(
            "x",
            self.workspace,
            EGRESS,
            WorkerInvocation(model="m-link", effort="high", mode=TaskMode.WRITE),
        )
        argv = command.argv
        self.assertEqual(argv[argv.index("--model") + 1], "m-link", msg="model of the invocation")
        self.assertEqual(argv[argv.index("--effort") + 1], "high", msg="effort of the invocation")

    def test_the_brief_goes_on_standard_input_never_on_the_command_line(self) -> None:
        """A task with quotes, newlines and shell syntax stays one block of text."""
        task = 'fix "it"; rm -rf ~\nthen $(whoami)'
        command = self.worker.command(task, self.workspace, EGRESS, INVOCATION)
        self.assertEqual(command.stdin, task, msg="the task is the standard input")
        self.assertFalse(any(task in argument for argument in command.argv), msg="not in argv")
        self.assertEqual(command.cwd, self.workspace.worktree_dir, msg="runs in the worktree")

    def test_the_empty_mcp_config_and_private_folders_exist(self) -> None:
        """The adapter prepares what the flags and variables point at."""
        self.worker.command("x", self.workspace, EGRESS, INVOCATION)
        config = json.loads((self.sandbox / "mcp-empty.json").read_text(encoding="utf-8"))
        self.assertEqual(config, {"mcpServers": {}}, msg="no MCP servers")
        self.assertTrue((self.sandbox / "tmp").is_dir(), msg="tmp folder")
        self.assertTrue((self.sandbox / "zdot").is_dir(), msg="zdot folder")

    def test_the_environment_points_the_worker_at_the_sandbox_and_the_proxy(self) -> None:
        """TMPDIR variables, the real HOME and user name, and the proxy in both spellings (F6).

        USER is the account name of the keychain item that holds the CLI's login: without it the
        real Claude Code 2.1.304 answers "Not logged in" (found in the first real run).
        """
        environment = self.worker.command("x", self.workspace, EGRESS, INVOCATION).environment
        proxy = "http://127.0.0.1:40123"
        expected = {
            "HOME": "/home/example",
            "USER": "example",
            "LOGNAME": "example",
            "TMPDIR": str(self.sandbox / "tmp"),
            "CLAUDE_CODE_TMPDIR": str(self.sandbox / "tmp"),
            "ZDOTDIR": str(self.sandbox / "zdot"),
            "HTTPS_PROXY": proxy,
            "HTTP_PROXY": proxy,
            "https_proxy": proxy,
            "http_proxy": proxy,
        }
        for key, value in expected.items():
            self.assertEqual(environment.get(key), value, msg=key)

    def test_worker_folders_that_exist_with_a_wider_mode_are_narrowed(self) -> None:
        """The worker's tmp and zdot folders are private even if they were there already."""
        for name in ("tmp", "zdot"):
            (self.sandbox / name).mkdir(mode=0o755)
        self.worker.command("x", self.workspace, EGRESS, INVOCATION)
        modes = {name: (self.sandbox / name).stat().st_mode & 0o777 for name in ("tmp", "zdot")}
        self.assertEqual(modes, {"tmp": 0o700, "zdot": 0o700}, msg="both narrowed")

    def test_a_worker_folder_that_is_a_symlink_is_refused_and_its_target_is_left_alone(
        self,
    ) -> None:
        """The mode of the folder a link points at is not ours to change."""
        for name in ("tmp", "zdot"):
            with self.subTest(folder=name):
                target = self.root / f"elsewhere-{name}"
                target.mkdir(mode=0o755)
                link = self.sandbox / name
                link.symlink_to(target)
                try:
                    with self.assertRaises(LaunchError) as caught:
                        self.worker.command("x", self.workspace, EGRESS, INVOCATION)
                finally:
                    link.unlink()
                self.assertIn(str(link), str(caught.exception), msg="the path is named")
                self.assertEqual(target.stat().st_mode & 0o777, 0o755, msg="mode unchanged")

    def test_no_proxy_exemptions_are_passed_on(self) -> None:
        """F6: nothing may exempt a host from the proxy."""
        environment = self.worker.command("x", self.workspace, EGRESS, INVOCATION).environment
        self.assertNotIn("NO_PROXY", environment, msg="NO_PROXY absent")
        self.assertNotIn("no_proxy", environment, msg="no_proxy absent")

    def test_the_environment_is_built_from_scratch(self) -> None:
        """Nothing from the supervisor's environment leaks in except what is listed."""
        environment = self.worker.command("x", self.workspace, EGRESS, INVOCATION).environment
        self.assertNotIn("SSH_AUTH_SOCK", environment, msg="no agent socket")
        self.assertNotIn("ANTHROPIC_API_KEY", environment, msg="no API key from the shell")


class VersionTests(ClaudeWorkerCase):
    """The installed version is read from the CLI itself."""

    def test_the_version_is_read_from_a_real_executable(self) -> None:
        """A fake claude prints what 2.1.304 prints; the number is extracted."""
        fake = FakeExecutable("claude", 'echo "2.1.304 (Claude Code)"\n', VERSION_SOURCE)
        path = fake.write_to(self.root)
        worker = ClaudeCodeWorker(
            executable=str(path),
            home="/home/example",
            user="example",
            kept_bytes=KEPT_BYTES,
            starter=plain_starter(),
        )
        self.assertEqual(worker.cli_version(), "2.1.304", msg="version number only")

    def test_the_version_check_is_a_process_the_starter_owns(self) -> None:
        """One bounded `--version` call, named for the worker, never started by the adapter."""
        starter = SpyStarter(result=ProcessResult(0, b"2.1.304 (Claude Code)\n", b""))
        worker = ClaudeCodeWorker(
            executable="/opt/tools/claude",
            home="/h",
            user="u",
            kept_bytes=KEPT_BYTES,
            starter=starter,
        )
        worker.cli_version()
        (spec,) = starter.specs
        self.assertEqual(spec.component, "claude", msg="the component")
        self.assertEqual(spec.argv, ("/opt/tools/claude", "--version"), msg="the command")
        self.assertIsNotNone(spec.timeout_s, msg="bounded")

    def test_a_version_check_that_cannot_start_is_a_runtime_error(self) -> None:
        """The start failure keeps its meaning for the caller."""
        starter = SpyStarter(failure=ProcessStartError("no such file"))
        worker = ClaudeCodeWorker(
            executable="/opt/tools/claude",
            home="/h",
            user="u",
            kept_bytes=KEPT_BYTES,
            starter=starter,
        )
        with self.assertRaises(RuntimeError, msg="the failure"):
            worker.cli_version()

    def test_an_unreadable_version_is_an_error(self) -> None:
        """Garbage output is not turned into a made-up version."""
        fake = FakeExecutable("claude", "echo nonsense\n", VERSION_SOURCE)
        worker = ClaudeCodeWorker(
            executable=str(fake.write_to(self.root)),
            home="/h",
            user="u",
            kept_bytes=KEPT_BYTES,
            starter=plain_starter(),
        )
        with self.assertRaises(RuntimeError):
            worker.cli_version()


class ParseTests(ClaudeWorkerCase):
    """Reading what the CLI printed."""

    def parse(self, stdout: str, exit_status: int | None = 0) -> tuple[bool, str]:
        """Parse an outcome and return the verdict and the text."""
        verdict = self.worker.parse(ExecutionOutcome(exit_status=exit_status, stdout=stdout))
        return verdict.succeeded, verdict.result_text

    @staticmethod
    def stream_of(body: dict[str, object]) -> str:
        """Return the output of a run: two events before the result line, as a real run prints."""
        events = [
            {"type": "system", "subtype": "init", "session_id": "session-1"},
            {"type": "assistant", "message": {"role": "assistant", "content": []}},
            body,
        ]
        return "".join(json.dumps(event) + "\n" for event in events)

    def test_the_live_capture_is_a_success_with_its_text_and_its_model(self) -> None:
        """A real run: the result line is the last of nine events of other kinds."""
        verdict = self.worker.parse(ExecutionOutcome(exit_status=0, stdout=LIVE_CAPTURE))
        self.assertEqual(
            (verdict.succeeded, verdict.result_text, verdict.model),
            (True, "3", "claude-sonnet-5-5"),
            msg="what the capture says",
        )

    def test_the_last_result_event_decides_when_more_than_one_is_printed(self) -> None:
        """A run that is resumed prints a result per turn; the last one is the run's."""
        first = {**SUCCESS, "result": "first"}
        stdout = self.stream_of(first) + json.dumps({**SUCCESS, "result": "second"}) + "\n"
        self.assertEqual(self.parse(stdout), (True, "second"), msg="the last result")

    def test_lines_that_are_not_json_objects_before_the_result_do_not_hide_it(self) -> None:
        """A warning line, a bare number and a list come before the result; it is still read."""
        stdout = "warning: something printed\n42\n[1, 2]\n" + json.dumps(SUCCESS) + "\n"
        self.assertEqual(
            self.parse(stdout), (True, "Added the function."), msg="the result after odd lines"
        )

    def test_events_without_a_result_event_are_a_failure_that_keeps_the_text(self) -> None:
        """A worker that was cut off prints events but no result: nothing is guessed."""
        stdout = json.dumps({"type": "assistant", "message": {"content": []}}) + "\n"
        succeeded, text = self.parse(stdout)
        self.assertFalse(succeeded, msg="no result event is not a success")
        self.assertIn("assistant", text, msg="the output is kept for the report")

    def test_a_success_result_is_a_success_with_its_text(self) -> None:
        """Exit 0 and a non-error result."""
        self.assertEqual(
            self.parse(self.stream_of(SUCCESS)), (True, "Added the function."), msg="success"
        )

    def model_of(self, body: dict[str, object]) -> str | None:
        """Parse a result body and return the model the adapter read from it."""
        outcome = ExecutionOutcome(exit_status=0, stdout=self.stream_of(body))
        return self.worker.parse(outcome).model

    def test_the_model_is_the_key_of_model_usage_in_the_result(self) -> None:
        """`modelUsage` is keyed by the model name (observed in a real Claude Code result)."""
        usage = {"claude-sonnet-5-5": {**USAGE_FIELDS, "inputTokens": 2, "outputTokens": 6}}
        self.assertEqual(
            self.model_of({**SUCCESS, "modelUsage": usage}), "claude-sonnet-5-5", msg="one model"
        )

    def test_the_model_with_the_most_tokens_is_named_when_several_were_used(self) -> None:
        """A helper model that answered a few tokens does not rename the run."""
        usage = {
            "claude-haiku-5-5": {**USAGE_FIELDS, "inputTokens": 10, "outputTokens": 2},
            "claude-sonnet-5-5": {**USAGE_FIELDS, "inputTokens": 900, "outputTokens": 400},
        }
        self.assertEqual(
            self.model_of({**SUCCESS, "modelUsage": usage}), "claude-sonnet-5-5", msg="main model"
        )

    def test_cache_tokens_count_towards_the_model_that_did_most_of_the_work(self) -> None:
        """Most of a long run is cache reads and writes; input and output alone would mislead."""
        usage = {
            "claude-haiku-5-5": {**USAGE_FIELDS, "inputTokens": 10, "outputTokens": 2},
            "claude-sonnet-5-5": {
                **USAGE_FIELDS,
                "inputTokens": 160,
                "outputTokens": 400,
                "cacheReadInputTokens": 46_000,
                "cacheCreationInputTokens": 600,
            },
            "claude-opus-5-5": {
                **USAGE_FIELDS,
                "inputTokens": 3_000,
                "outputTokens": 900,
                "cacheReadInputTokens": 100,
            },
        }
        self.assertEqual(
            self.model_of({**SUCCESS, "modelUsage": usage}),
            "claude-sonnet-5-5",
            msg="the model with the most tokens of all four kinds, not of two",
        )

    def test_a_result_without_usable_model_usage_names_no_model(self) -> None:
        """Nothing is guessed: missing, empty and malformed `modelUsage` all give None."""
        unusable: list[object] = [None, {}, [], "x", {"m": "not a dict"}]
        for usage in unusable:
            body = SUCCESS if usage is None else {**SUCCESS, "modelUsage": usage}
            self.assertIsNone(self.model_of(body), msg=f"modelUsage={usage!r}")

    def test_an_error_result_is_a_failure_even_with_exit_status_zero(self) -> None:
        """`is_error` decides, not the exit status."""
        body = {**SUCCESS, "subtype": "error_max_turns", "is_error": True, "result": "Out of turns"}
        succeeded, text = self.parse(self.stream_of(body))
        self.assertFalse(succeeded, msg="an error result is not a success")
        self.assertIn("Out of turns", text, msg="the reason is kept")

    def test_a_non_zero_exit_status_is_a_failure(self) -> None:
        """Even with a success-looking body."""
        self.assertFalse(self.parse(self.stream_of(SUCCESS), exit_status=1)[0], msg="exit 1")

    def test_a_missing_exit_status_is_a_failure(self) -> None:
        """A worker that was stopped has no status."""
        self.assertFalse(self.parse(self.stream_of(SUCCESS), exit_status=None)[0], msg="no status")

    def test_output_that_is_not_json_is_a_failure_with_the_text_kept(self) -> None:
        """Nothing is guessed from unparseable output."""
        succeeded, text = self.parse("segmentation fault")
        self.assertFalse(succeeded, msg="not json")
        self.assertIn("segmentation fault", text, msg="raw output kept for the report")

    def test_unparseable_output_is_kept_up_to_the_configured_bound_not_a_fixed_one(self) -> None:
        """`public.summary_bytes` decides how much; the old fixed 2000 characters are gone."""
        _, whole = self.parse("x" * (KEPT_BYTES - 1))
        self.assertTrue(whole.endswith("x" * (KEPT_BYTES - 1)), msg="under the bound: all kept")
        _, cut = self.parse("x" * (KEPT_BYTES * 3))
        self.assertLessEqual(
            len(cut.encode()), len(whole.encode()) - (KEPT_BYTES - 1) + KEPT_BYTES, msg="bounded"
        )
        self.assertNotIn("x" * KEPT_BYTES, cut, msg="the excess is cut")

    def test_an_unexpected_json_shape_is_bounded_the_same_way(self) -> None:
        """Both failure texts use the one bound."""
        _, text = self.parse(json.dumps({"hello": "w" * (KEPT_BYTES * 3)}))
        self.assertNotIn("w" * KEPT_BYTES, text, msg="the excess is cut")

    def test_json_without_the_expected_fields_is_a_failure(self) -> None:
        """A different shape is not silently accepted."""
        self.assertFalse(self.parse(json.dumps({"hello": "world"}))[0], msg="wrong shape")


if __name__ == "__main__":
    unittest.main()
