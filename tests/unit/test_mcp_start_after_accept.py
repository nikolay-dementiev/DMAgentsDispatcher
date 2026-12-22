"""A `route` or `start` call that fails after storing its run names the run in its payload.

The start here is the real use case over fakes, so a failure travels from the place that raises
it to the tool's structured content.
"""

import unittest

from agents_dispatcher.application.errors import RunStoreError
from agents_dispatcher.application.schema_check import check
from agents_dispatcher.application.tool_outcome import ToolOutcome
from agents_dispatcher.domain.routing import Rejected
from tests.support.reply import error_of
from tests.support.routing import REFUSED
from tests.support.run_spies import RUN_ID
from tests.unit.test_cli_start_after_accept import EXPECTED, book_over
from tests.unit.test_mcp_server import Rig as ServerRig
from tests.unit.test_mcp_server import result_of
from tests.unit.test_start_failure_after_accept import SITES, fail_with
from tests.unit.test_start_run import Rig, make_rig
from tests.unit.test_tool_endpoint import make_endpoint, never, output_schema

ID = RUN_ID.value
SUBMISSION: dict[str, object] = {"repo": "/work/example", "task": "add a function"}
TOOLS: tuple[tuple[str, dict[str, object]], ...] = (
    ("route", SUBMISSION),
    ("start", {**SUBMISSION, "provider": "codex"}),
)


class ToolFailureTests(unittest.TestCase):
    """Both submitting tools, over the real use case."""

    def call(self, name: str, arguments: dict[str, object], rig: Rig) -> ToolOutcome:
        """Call the tool and check its payload against the schema it publishes."""
        endpoint = make_endpoint(book_over(rig))
        outcome = endpoint.call(name, arguments, never)
        violation = check(output_schema(endpoint, name), outcome.payload)
        self.assertIsNone(violation, msg=f"{name} conforms to its output schema")
        return outcome

    def test_every_failure_after_the_accept_names_the_run(self) -> None:
        """The code and the message are the failure's own; the id is beside them."""
        for name, arguments in TOOLS:
            for site in SITES:
                with self.subTest(tool=name, site=site.name):
                    expected = EXPECTED[site.name]
                    outcome = self.call(name, arguments, site.build())
                    error = {"code": expected.code, "message": expected.message}
                    self.assertTrue(outcome.is_error, msg="an error")
                    self.assertEqual(
                        error_of(outcome.payload), {**error, "run_id": ID}, msg="names the run"
                    )

    def test_a_value_error_after_the_accept_keeps_its_code_and_names_the_run(self) -> None:
        """The tools have always called a `ValueError` an invalid argument."""
        for name, arguments in TOOLS:
            with self.subTest(tool=name):
                rig = make_rig()
                fail_with(rig.book, "find", ValueError("a stored value cannot be read"))
                outcome = self.call(name, arguments, rig)
                error = {"code": "INVALID_ARGUMENT", "message": "a stored value cannot be read"}
                self.assertEqual(
                    error_of(outcome.payload), {**error, "run_id": ID}, msg="names the run"
                )

    def test_a_failure_that_stored_nothing_names_no_run(self) -> None:
        """The input bound and a rejection keep the members they had."""
        for name, arguments in TOOLS:
            rejected = make_rig()
            rejected.router.decision = Rejected((REFUSED,), task_type=None)
            cases = (
                (make_rig(input_bytes=1), ["code", "message"]),
                (rejected, ["code", "message", "rejection"]),
            )
            for rig, members in cases:
                with self.subTest(tool=name, members=members):
                    outcome = self.call(name, arguments, rig)
                    self.assertEqual(list(error_of(outcome.payload)), members, msg="no run_id")


class ServerAnswerTests(unittest.TestCase):
    """The answer on the wire, from `tools/call` to the structured content."""

    def test_a_start_that_loses_the_store_after_the_accept_answers_with_the_run(self) -> None:
        """An error result whose structured content names the stored run."""
        rig = make_rig()
        fail_with(rig.book, "find", RunStoreError("the store is gone"))
        server = ServerRig(served=make_endpoint(book_over(rig)))
        server.call(1, "start", {**SUBMISSION, "provider": "codex"})
        server.lanes.run_all()
        (message,) = server.take()
        result = result_of(message)
        error = {"code": "RUN_STORE_ERROR", "message": "the store is gone"}
        self.assertTrue(result["isError"], msg="an error result")
        self.assertEqual(
            error_of(dict(result["structuredContent"])),  # type: ignore[call-overload]
            {**error, "run_id": ID},
            msg="names the run",
        )


if __name__ == "__main__":
    unittest.main()
