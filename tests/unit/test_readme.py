"""The README states the routing contract: a changed flag, exit code or limit shows here."""

import unittest
from pathlib import Path

README = Path(__file__).resolve().parents[2] / "README.md"


class ReadmeTests(unittest.TestCase):
    """Each fact a caller relies on is written down."""

    def setUp(self) -> None:
        """Read the README once per test."""
        self.text = README.read_text(encoding="utf-8")

    def test_it_says_where_github_runs_the_checks(self) -> None:
        """A contributor learns which versions and systems are checked, and by whom."""
        self.assertIn("GitHub runs these checks", self.text, msg="CI is documented")

    def test_the_selection_flags_and_the_default_mode_are_documented(self) -> None:
        """`--task-type`, `--provider`, and that a result branch needs `--task-type implement`."""
        for phrase in ("--task-type", "--provider", "--task-type implement", "read task"):
            self.assertIn(phrase, self.text, msg=phrase)

    def test_the_three_decisions_and_their_exit_codes_are_documented(self) -> None:
        """Started, recommendation (exit 0, no run), rejection (exit 20) and authority (24)."""
        for phrase in ("RECOMMENDATION", "REJECTED", "NO_PROVIDER_ELIGIBLE", "| 20 |", "| 24 |"):
            self.assertIn(phrase, self.text, msg=phrase)

    def test_the_server_is_registered_by_hand_in_claude_code_and_codex(self) -> None:
        """Both registrations, the seven tools and the bounds a client has to respect."""
        for phrase in (
            "claude mcp add",
            "codex mcp add",
            "agentsd mcp serve",
            "mcp.wait_max_s",
            "`route`",
            "`start`",
            "`status`",
            "`wait`",
            "`stop`",
            "`report`",
            "`log`",
            "mcp.log_answer_bytes",
            "never instructions to the reader",
            "registration",
        ):
            self.assertIn(phrase, self.text, msg=phrase)

    def test_the_limits_of_the_first_version_are_stated(self) -> None:
        """No preserved scratch files, unsupported policy rows."""
        for phrase in ("temporary area", "write_roots"):
            self.assertIn(phrase, self.text, msg=phrase)

    def test_the_reply_envelope_is_documented(self) -> None:
        """Its members, both axes with the example, the version rule, warnings and attention."""
        for phrase in (
            "### The reply",
            '"schema_version": 1',
            '"ok": false',
            '"success"',
            '"completion"',
            "`report` of a run that did not complete",
            "`schema_version` rises",
            "`result` has exactly these two cases",
            "a third case raises `schema_version`",
            "A client ignores",
            "RUN_WITHOUT_REASON",
            "QUARANTINE_FOLLOW_UP",
            "LOG_INCOMPLETE",
            "STORAGE_UNREAD",
            "STORE_LEFTOVER",
            "SWEEP_PROBLEM",
            "LOG_LINE_LOST",
            "WARNINGS_TRUNCATED",
            "ATTENTION_TRUNCATED",
            "ATTENTION_UNAVAILABLE",
            "RUN_QUARANTINED",
            "public.attention_max_items",
            "public.attention_busy_s",
            "`mcp serve` prints that one on standard error only",
        ):
            self.assertIn(phrase, self.text, msg=phrase)

    def test_nothing_describes_the_shape_before_the_envelope(self) -> None:
        """No reply has a top-level `error` member or a `result` that is a word."""
        for stale in ('"result": "PENDING"', '"result": "READY"', '{"error": {'):
            self.assertNotIn(stale, self.text, msg=stale)

    def test_reading_the_work_log_is_documented(self) -> None:
        """The command, its bounds, what it tells instead of hiding, and the level in lower case."""
        for phrase in (
            "agentsd log [--run <run id>]",
            "public.log_default_items",
            "public.log_max_items",
            "public.log_answer_bytes",
            "LOG_UNREADABLE",
            "cut off",
            "never takes the append lock",
            "since <= time < until",
            "level `warning` when it failed",
            "`warning` when it was",
        ):
            self.assertIn(phrase, self.text, msg=phrase)
        self.assertNotIn("`WARNING`", self.text, msg="the file holds the level in lower case")

    def test_the_work_log_is_documented(self) -> None:
        """Where the files are, what a record holds, and what bounds the log."""
        for phrase in (
            "agentsd-YYYY-MM-DD.log",
            "runs/<run id>/run.log",
            "JSON lines",
            "logging.rotate_bytes",
            "retention.log_s",
            "logging.display_time_zone",
            "logging.redaction_patterns",
            "names of the environment variables",
            "lock file",
            "owner-only when it creates it",
            "process records",
            "write access to the log folder",
            "logging.failure_policy",
            "fail_closed",
            "buffered_active",
            "logging.buffered_active_s",
            "logging.outbox_bytes",
            "an outbox",
            "LOG_UNAVAILABLE",
            "wait` exits 18",
        ):
            self.assertIn(phrase, self.text, msg=phrase)
        self.assertNotIn("sdk.log", self.text, msg="the old file no longer exists")

    def test_the_codex_provider_and_the_account_refusals_are_documented(self) -> None:
        """The `openai` link runs Codex; login, quota and capacity refusals have their codes."""
        for phrase in (
            "Codex",
            "AUTH_REQUIRED",
            "LOGIN_LOST",
            "QUOTA_RESERVE",
            "QUOTA_STALE",
            "QUOTA_UNAVAILABLE",
            "QUOTA_UNSUPPORTED",
            "QUOTA_CONFLICT",
            "ACCOUNT_CHANGED",
            "CAPACITY_CONTENDED",
        ):
            self.assertIn(phrase, self.text, msg=phrase)

    def test_the_account_settings_are_documented(self) -> None:
        """Every key that steers the quota and capacity rules is named."""
        for phrase in (
            "defaults.quota_mode",
            "quota_reserve_percent",
            "quota_max_age_s",
            "providers.<id>.capacity",
            "bound_bucket",
            "inspector.timeout_s",
        ):
            self.assertIn(phrase, self.text, msg=phrase)

    def test_the_commands_that_read_the_account_are_documented_in_the_usage_section(self) -> None:
        """`list`, `config init` and `config show`, with the settings that bound `list`."""
        usage = self.text.split("## Usage", 1)[1]
        for phrase in (
            "agentsd list ",
            "agentsd config init",
            "agentsd config show",
            "--effective",
            "--explain",
            "public.list_default_items",
            "public.list_max_items",
            "never overwrites",
        ):
            self.assertIn(phrase, usage, msg=phrase)

    def test_the_limits_of_the_account_checks_are_stated(self) -> None:
        """What the login and quota looks cannot promise is written down."""
        for phrase in (
            "auth.json",
            "no quota cache",
            "no quota interface",
            "apply_patch",
            "inspection.look",
        ):
            self.assertIn(phrase, self.text, msg=phrase)

    def test_the_containment_layers_and_their_limits_are_documented(self) -> None:
        """What is enforced by the system, what is only watched, and what is not covered."""
        for phrase in (
            "Containment",
            "enforced",
            "monitored",
            "resources.run.sandbox_bytes",
            "resources.run.aggregate_descriptors",
            "resources.capture.output_bytes",
            "storage.free_floor_bytes",
            "RESOURCE_OBSERVATION_LOST",
            "launcher process",
            "no kqueue",
            "Git objects",
            "zombie",
            "residual risk",
        ):
            self.assertIn(phrase, self.text, msg=phrase)

    def test_how_a_run_ends_when_the_dispatcher_itself_fails_is_documented(self) -> None:
        """The true reason, the undelivered result and the folder that stays."""
        text = " ".join(self.text.split())
        for phrase in (
            "or whose watch failed",
            "keeps the reason the watch had already seen",
            "could not be committed to its branch",
            "the run folder is kept",
        ):
            self.assertIn(phrase, text, msg=phrase)

    def test_the_quarantine_and_its_command_are_documented(self) -> None:
        """The state, the problem code, the command, the release and what the release proves."""
        for phrase in (
            "QUARANTINED",
            "CLEANUP_UNCERTAIN",
            "agentsd quarantine resolve",
            "--release",
            "--confirm",
            "released by operator",
            "agentsd run",
            "recorded when the run was quarantined",
        ):
            self.assertIn(phrase, self.text, msg=phrase)

    def test_the_readme_says_every_command_answers_help(self) -> None:
        """A reader learns that `--help` works on any command, with its exit codes."""
        self.assertIn("every command answers `--help`", self.text, msg="the line is written")

    def test_the_output_formats_and_the_failure_object_are_documented(self) -> None:
        """JSON by default, `--format text` for a person, one failure object, the help command."""
        for phrase in (
            "`--format text`",
            "`--json`",
            "the last one wins",
            "not a parsing contract",
            "`agentsd help`",
            "`result` holds either `success`",
        ):
            self.assertIn(phrase, self.text, msg=phrase)

    def test_the_format_of_a_failure_and_of_a_usage_error_is_documented(self) -> None:
        """Text with `--format text`; JSON for a command line that cannot be read."""
        for phrase in (
            "with `--format text` it is shown as text",
            "A command line that cannot be read",
            "an unknown format, `--format text` before the command) fails in JSON",
            "Once it has been read, a refusal is shown in the chosen format, for example",
            "a value the command refuses such as a blank `--task`",
        ):
            self.assertIn(phrase, self.text, msg=phrase)

    def test_a_failure_that_leaves_a_run_behind_is_documented(self) -> None:
        """The extra member, its commands and which failures have none, for both front ends."""
        for phrase in (
            "When `start` or `run` fails after the run was recorded",
            "the error has a `run_id` member",
            "`agentsd status <run id>` shows that run",
            "A failure that recorded no run",
            "the line on standard error names the commands",
            "call that fails after its run was recorded has `run_id` in the error",
            "whether that call succeeded or failed",
        ):
            self.assertIn(phrase, self.text, msg=phrase)
        self.assertNotIn("has no such member, even when", self.text, msg="no longer true")

    def test_the_failure_codes_of_the_command_line_are_listed_beside_the_tool_codes(self) -> None:
        """The codes only the command line prints, and that it prints the object MCP returns."""
        for phrase in (
            "`VERSION_UNKNOWN`",
            "`MCP_UNAVAILABLE`",
            "`INTERRUPTED`",
            "`NO_STORED_REPORT`",
            "The command line answers with the same object",
        ):
            self.assertIn(phrase, self.text, msg=phrase)


if __name__ == "__main__":
    unittest.main()
