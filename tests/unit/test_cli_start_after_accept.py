"""A start that fails after storing its run names the run, on `start` and on `run`.

The start here is the real use case over fakes, so a failure travels from the place that raises
it to the printed object.
"""

import shlex
import unittest
from dataclasses import dataclass

from agents_dispatcher.domain.routing import Rejected
from tests.support.cli_book import Book, invoke
from tests.support.cli_failure import failure_reply
from tests.support.reply import reply_error
from tests.support.routing import REFUSED
from tests.support.run_spies import RUN_ID
from tests.unit.test_start_failure_after_accept import SITES
from tests.unit.test_start_run import Rig, make_rig

ID = RUN_ID.value
SUBMIT = ["--repo", "/work/example", "--task", "add a function"]
COMMANDS = (["start", "--provider", "codex", *SUBMIT], ["run", *SUBMIT])
STORE_GONE = "the store is gone"
STATUS = f"follow it with 'agentsd status {ID}'"
STATUS_OR_STOP = f"{STATUS} or end it with 'agentsd stop {ID} --reason abandoned'"
STATUS_OR_REPORT = f"{STATUS} or 'agentsd report {ID}'"
LOST = f"run {ID} LAUNCH_LOST: the supervisor did not take over the run within 30 s"
VANISHED = f"run {ID} LAUNCH_LOST: run {ID} vanished from the store right after it was accepted"
INTERRUPTED = (
    f"run {ID} was accepted and may still start in the background (it is closed as "
    f"LAUNCH_LOST if no supervisor claims it); follow it with 'agentsd wait {ID}' "
    f"or end it with 'agentsd stop {ID} --reason interrupted'"
)


@dataclass(frozen=True)
class Printed:
    """What a command shows for one failure."""

    exit_code: int
    code: str
    message: str
    line: str


def _unnamed(code: str, message: str) -> Printed:
    """Expect a failure whose message does not name the run: the line puts the run first."""
    return Printed(1, code, message, f"run {ID}: {message}; {STATUS_OR_STOP}")


EXPECTED = {
    "the claim wait cannot read the run": _unnamed("RUN_STORE_ERROR", STORE_GONE),
    "an unclaimed run cannot be closed": _unnamed("RUN_STORE_ERROR", STORE_GONE),
    "a claimed run cannot be read": _unnamed("RUN_STORE_ERROR", STORE_GONE),
    "the launcher breaks unexpectedly": _unnamed(
        "FAILURE", "unexpected OSError: too many open files"
    ),
    "no supervisor takes the run over": Printed(
        17, "LAUNCH_LOST", LOST, f"{LOST}; {STATUS_OR_REPORT}"
    ),
    "a claimed run vanished": Printed(
        17, "LAUNCH_LOST", VANISHED, f"{VANISHED}; {STATUS_OR_REPORT}"
    ),
    "the caller is interrupted": Printed(3, "START_INTERRUPTED", INTERRUPTED, INTERRUPTED),
}


def book_over(rig: Rig) -> Book:
    """Return a command-line book whose start is the real use case over the rig's fakes."""
    book = Book()
    book.start = rig.start  # type: ignore[assignment]
    return book


class NamesTheRunTests(unittest.TestCase):
    """Every site, both commands: one object with the run, one line that says what to do."""

    def test_every_failure_after_the_accept_names_the_run(self) -> None:
        """The exit code, the code and the message are the failure's own."""
        self.assertEqual({site.name for site in SITES}, set(EXPECTED), msg="every site is here")
        for argv in COMMANDS:
            for site in SITES:
                with self.subTest(command=argv[0], site=site.name):
                    expected = EXPECTED[site.name]
                    book = book_over(site.build())
                    outcome = invoke(argv, book)
                    error = {"code": expected.code, "message": expected.message}
                    self.assertEqual(outcome.code, expected.exit_code, msg="the exit code")
                    self.assertEqual(
                        outcome.stdout,
                        failure_reply(argv[0], {**error, "run_id": ID}),
                        msg="one object that names the run",
                    )
                    self.assertEqual(
                        outcome.stderr, f"agentsd: error: {expected.line}\n", msg="the line"
                    )
                    self.assertEqual(book.wait.calls, [], msg="nothing is followed")

    def test_the_stop_command_runs_as_printed(self) -> None:
        """A caller can copy the command: it is accepted and asks for the stop."""
        outcome = invoke(COMMANDS[0], book_over(SITES[0].build()))
        command = outcome.stderr.split("or end it with '")[1].split("'")[0]
        book = Book()
        stopped = invoke(shlex.split(command)[1:], book)
        self.assertEqual(stopped.code, 0, msg=stopped.stderr)
        self.assertEqual(book.stop.calls, [(RUN_ID, "abandoned")], msg="the stop was asked for")


class NothingStoredTests(unittest.TestCase):
    """Before the accept there is no run to name."""

    def test_the_input_bound_and_a_rejection_name_no_run(self) -> None:
        """The objects have the members they had."""
        for argv in COMMANDS:
            rejected = make_rig()
            rejected.router.decision = Rejected((REFUSED,), task_type=None)
            cases = (
                (make_rig(input_bytes=1), 2, ["code", "message"]),
                (rejected, 20, ["code", "message", "rejection"]),
            )
            for rig, exit_code, members in cases:
                with self.subTest(command=argv[0], exit_code=exit_code):
                    outcome = invoke(argv, book_over(rig))
                    self.assertEqual(outcome.code, exit_code, msg="the exit code")
                    self.assertEqual(list(reply_error(outcome.stdout)), members, msg="no run_id")
                    self.assertNotIn("agentsd status", outcome.stderr, msg="nothing to follow")


if __name__ == "__main__":
    unittest.main()
