"""What a command prints conforms to the schema of the MCP tool that answers the same question.

Owner decision 2026-11-22: the quarantine answer has a schema constant beside the
tool schemas, and every command-line unit scenario is checked against the schema of its command.
An output that no schema names fails the check; nothing is skipped without a stated reason.
"""

import json
import unittest

from agents_dispatcher.application.public_views import quarantine_payload
from agents_dispatcher.application.quarantine_resolution import Resolution, ResolutionOutcome
from agents_dispatcher.application.schema_check import check
from agents_dispatcher.application.tool_schemas import (
    FAILURE_SCHEMA,
    QUARANTINE_RESOLVE_SCHEMA,
    tool_definitions,
)
from tests.support.cli_schema_check import assert_conforms
from tests.support.run_spies import RUN_ID

ID = RUN_ID.value
ERROR = {"code": "FAILURE", "message": "x"}


def reply_of(result: dict[str, object], **members: object) -> dict[str, object]:
    """Return an envelope around one case of `result`, with members replaced by name."""
    return {
        "schema_version": 1,
        "operation": "x",
        "ok": False,
        "result": result,
        "warnings": [],
        "attention": [],
    } | members


FAILURE = json.dumps(reply_of({"error": ERROR}))
STARTED = json.dumps(reply_of({"success": {"run_id": ID, "state": "STARTING"}}))


class QuarantineSchemaTests(unittest.TestCase):
    """The constant says what `quarantine resolve` prints."""

    def answer(self, outcome: ResolutionOutcome) -> dict[str, object]:
        """Return the object a resolution with this outcome is shown as."""
        return quarantine_payload(Resolution(RUN_ID, outcome))

    def test_the_payload_of_every_outcome_conforms(self) -> None:
        """A settled run and a held one."""
        for outcome in ResolutionOutcome:
            with self.subTest(outcome=outcome.name):
                document = reply_of({"success": self.answer(outcome)})
                self.assertIsNone(check(QUARANTINE_RESOLVE_SCHEMA, document), msg="conforms")

    def test_a_missing_member_and_an_extra_member_are_refused(self) -> None:
        """The answer is closed and complete."""
        payload = self.answer(ResolutionOutcome.SETTLED)
        without = {key: value for key, value in payload.items() if key != "outcome"}
        for bad in (without, {**payload, "extra": 1}):
            with self.subTest(members=sorted(bad)):
                found = check(QUARANTINE_RESOLVE_SCHEMA, reply_of({"success": bad}))
                self.assertIsNotNone(found, msg="refused")


class EnvelopeSchemaTests(unittest.TestCase):
    """The frame every output schema shares."""

    def test_an_error_wants_a_code_and_a_message_and_may_say_more(self) -> None:
        """Further members depend on the code."""
        for good in (ERROR, {**ERROR, "run_id": ID}, {**ERROR, "rejection": {}}):
            with self.subTest(good=sorted(good)):
                self.assertIsNone(check(FAILURE_SCHEMA, reply_of({"error": good})), msg="conforms")
        for bad in ({"code": "FAILURE"}, {"message": "x"}, {**ERROR, "run_id": "zzz"}):
            with self.subTest(bad=sorted(bad)):
                self.assertIsNotNone(check(FAILURE_SCHEMA, reply_of({"error": bad})), msg="refused")

    def test_the_result_has_exactly_one_case(self) -> None:
        """Both cases, none, or an unknown one are refused."""
        schema = tool_schema("status")
        both: dict[str, object] = {"success": {}, "error": ERROR}
        other: dict[str, object] = {"other": {}}
        for result in (both, {}, other):
            with self.subTest(result=sorted(result)):
                self.assertIsNotNone(check(schema, reply_of(result)), msg="refused")

    def test_every_member_of_the_envelope_is_required_and_no_other_is_allowed(self) -> None:
        """A closed object of six members."""
        whole = reply_of({"error": ERROR})
        for member in whole:
            with self.subTest(member=member):
                without = {key: value for key, value in whole.items() if key != member}
                self.assertIsNotNone(check(FAILURE_SCHEMA, without), msg="required")
        self.assertIsNotNone(check(FAILURE_SCHEMA, {**whole, "extra": 1}), msg="closed")


def tool_schema(name: str) -> dict[str, object]:
    """Return the output schema of a tool."""
    for tool in tool_definitions(20.0):
        schema = tool["outputSchema"]
        if tool["name"] == name and isinstance(schema, dict):
            return schema
    message = f"no tool {name}"
    raise AssertionError(message)


class HookTests(unittest.TestCase):
    """The check of a command's stdout, and what it refuses to skip."""

    def test_each_command_accepts_its_own_object_and_the_failure_object(self) -> None:
        """A started run for `start`; a failure object for any command."""
        assert_conforms(["start", "--repo", "r", "--task", "t"], STARTED)
        assert_conforms(["status", ID], FAILURE)
        assert_conforms(["quarantine", "resolve", ID], FAILURE)

    def test_an_object_of_the_wrong_command_is_refused(self) -> None:
        """A started run is not a status."""
        with self.assertRaises(AssertionError, msg="a started run is no status"):
            assert_conforms(["status", ID], STARTED)

    def test_output_that_is_not_json_is_refused_unless_the_format_says_text(self) -> None:
        """Text on stdout is explained by `--format text`, never by itself."""
        with self.assertRaises(AssertionError, msg="stdout is not JSON"):
            assert_conforms(["status", ID], "run is RUNNING\n")
        assert_conforms(["status", "--format", "text", ID], "run is RUNNING\n")

    def test_empty_output_is_refused_for_a_command_that_prints_an_object(self) -> None:
        """A silent command is a defect."""
        with self.assertRaises(AssertionError, msg="nothing printed"):
            assert_conforms(["status", ID], "")

    def test_help_and_version_are_explained_skips(self) -> None:
        """They print text by design."""
        assert_conforms(["status", "--help"], "usage: ...\n")
        assert_conforms(["help", "status"], "usage: ...\n")
        assert_conforms(["--version"], "agentsd 1.0\n")


if __name__ == "__main__":
    unittest.main()
