"""Tests of the reply type: six members, a result that is success or error, never both."""

import unittest
from dataclasses import dataclass

from agents_dispatcher.application.reply import (
    AttentionItem,
    CommonError,
    Failure,
    Notice,
    RejectedError,
    Reply,
    RunError,
    Success,
)

MEMBERS = ["schema_version", "operation", "ok", "result", "warnings", "attention"]


@dataclass(frozen=True)
class _ForgetfulError:
    """An error type of its own whose details leave out the code and the message."""

    code: str = "TEAPOT"
    message: str = "no coffee here"

    def as_dict(self) -> dict[str, object]:
        return {"kettle": "cold"}


class EnvelopeTests(unittest.TestCase):
    """What a reply looks like as plain values."""

    def test_a_success_has_the_six_members_in_order_and_one_case(self) -> None:
        """The answer of the operation sits under `success`."""
        reply = Reply("route", ok=True, result=Success({"state": "RUNNING"}), attention=())
        shown = reply.as_dict()
        self.assertEqual(list(shown), MEMBERS, msg="the members and their order")
        self.assertEqual(shown["schema_version"], 1, msg="the version")
        self.assertEqual(shown["operation"], "route", msg="the operation")
        self.assertIs(shown["ok"], True, msg="ok")
        self.assertEqual(shown["result"], {"success": {"state": "RUNNING"}}, msg="one case")
        self.assertEqual(shown["warnings"], [], msg="no warning is an empty list")
        self.assertEqual(shown["attention"], [], msg="looked, nothing open")

    def test_what_was_not_looked_at_is_null_not_empty(self) -> None:
        """`[]` states that nothing is open; `None` states that nobody looked."""
        shown = Reply(None, ok=False, result=Failure(CommonError("X", "m"))).as_dict()
        self.assertIsNone(shown["attention"], msg="not looked at")
        self.assertIsNone(shown["operation"], msg="no operation was recognised")

    def test_an_error_carries_what_goes_with_it_inside_the_case(self) -> None:
        """`run_id` and `rejection` are members of the error, not of the result."""
        cases = (
            (RunError("LAUNCH_LOST", "lost", "r-1"), {"run_id": "r-1"}),
            (RejectedError("NO_PROVIDER_ELIGIBLE", "none", {"a": 1}), {"rejection": {"a": 1}}),
        )
        for error, beside in cases:
            with self.subTest(code=error.code):
                shown = Reply("start", ok=False, result=Failure(error)).as_dict()
                expected = {"code": error.code, "message": error.message, **beside}
                self.assertEqual(shown["result"], {"error": expected}, msg="all inside")

    def test_a_new_error_type_needs_no_change_and_keeps_code_and_message(self) -> None:
        """The envelope adds the two members a client can always decode."""
        shown = Reply("stop", ok=False, result=Failure(_ForgetfulError())).as_dict()
        expected = {"code": "TEAPOT", "message": "no coffee here", "kettle": "cold"}
        self.assertEqual(shown["result"], {"error": expected}, msg="code and message first")

    def test_warnings_and_attention_are_written_as_their_members(self) -> None:
        """Both are lists of small closed objects."""
        reply = Reply(
            "list",
            ok=True,
            result=Success({}),
            warnings=(Notice("W", "careful"),),
            attention=(AttentionItem("q:r-1", "RUN_QUARANTINED", "held", "resolve it"),),
        )
        shown = reply.as_dict()
        self.assertEqual(shown["warnings"], [{"code": "W", "message": "careful"}], msg="warning")
        item = {"id": "q:r-1", "code": "RUN_QUARANTINED", "message": "held"}
        self.assertEqual(shown["attention"], [item | {"remedy": "resolve it"}], msg="attention")

    def test_a_failed_call_can_never_be_ok(self) -> None:
        """A caller that looks only at `ok` must not take a failure for success."""
        with self.assertRaises(ValueError):
            Reply("stop", ok=True, result=Failure(CommonError("X", "m")))

    def test_a_call_that_worked_may_report_something_not_clean(self) -> None:
        """A wait on a failed run: the case says success, `ok` says not all went well."""
        shown = Reply("wait", ok=False, result=Success({"completion": "READY"})).as_dict()
        self.assertIs(shown["ok"], False, msg="not clean")
        self.assertEqual(shown["result"], {"success": {"completion": "READY"}}, msg="it worked")


if __name__ == "__main__":
    unittest.main()
