"""The rule by which `rerun-lost-jobs.yml` asks GitHub again for jobs that never got a machine.

The script lives in the workflow file, which therefore needs no checkout; these tests run that text.
The answers are cut down from records of real runs of this repository (REST API, "workflow runs"
and "workflow jobs": https://docs.github.com/en/rest/actions/workflow-runs).
"""

import io
import textwrap
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any
from unittest import mock

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "rerun-lost-jobs.yml"
REPOSITORY = "example/project"
RUN = "/repos/example/project/actions/runs/100"
RERUN = ("POST", f"{RUN}/rerun-failed-jobs")


def script() -> dict[str, Any]:
    """Return the names the workflow's script defines, without running it as a program."""
    _, _, block = WORKFLOW.read_text(encoding="utf-8").partition("        run: |\n")
    names: dict[str, Any] = {"__name__": "rerun_lost_jobs"}
    exec(compile(textwrap.dedent(block), str(WORKFLOW), "exec"), names)  # noqa: S102 - this repository's own file
    return names


def run(**changes: object) -> dict[str, Any]:
    """Return the record of a finished pull request run that GitHub marked as failed."""
    record: dict[str, Any] = {
        "status": "completed",
        "conclusion": "failure",
        "run_attempt": 1,
        "run_number": 7,
        "workflow_id": 11,
        "event": "pull_request",
        "head_branch": "topic/a&b",
        "head_repository": {"id": 5},
    }
    return record | changes


def job(conclusion: str, *, started: bool) -> dict[str, Any]:
    """Return a job record; one that got no machine has runner 0 and no step."""
    return {
        "conclusion": conclusion,
        "runner_id": 1000 if started else 0,
        "steps": [{"name": "Set up job"}] if started else [],
    }


PASSED = job("success", started=True)
BROKEN = job("failure", started=True)
# GitHub records a job it found no machine for as cancelled.
LOST = job("cancelled", started=False)


class Api:
    """Answer the reads with records and remember every call."""

    def __init__(  # noqa: D107 - the fields are the answers
        self,
        record: dict[str, Any],
        jobs: list[dict[str, Any]],
        others: list[dict[str, Any]] | None = None,
    ) -> None:
        self.record = record
        self.jobs = jobs
        self.others = [record] if others is None else others
        self.total: int | None = None
        self.calls: list[tuple[str, str]] = []

    def __call__(self, method: str, path: str) -> dict[str, Any]:
        """Return what GitHub would return for this request."""
        self.calls.append((method, path))
        route = urllib.parse.urlsplit(path).path
        if method == "POST":
            return {}
        if route == RUN:
            return self.record
        if route in {f"{RUN}/attempts/{n}/jobs" for n in (1, 4, 5)}:
            total = len(self.jobs) if self.total is None else self.total
            return {"total_count": total, "jobs": self.jobs}
        if route == "/repos/example/project/actions/workflows/11/runs":
            return {"workflow_runs": self.others}
        unexpected = f"unexpected call {method} {path}"
        raise AssertionError(unexpected)


class RerunRuleTests(unittest.TestCase):
    """When the lost jobs are asked for again, and when the red run is left as it is."""

    def asked(self, api: Api, attempt: int = 1) -> bool:
        """Run the script's decision and say whether it asked for a re-run."""
        script()["main"](api, REPOSITORY, 100, attempt)
        return RERUN in api.calls

    def test_a_lost_job_beside_passed_ones_is_asked_for_once(self) -> None:
        """The one case that asks, with one call that writes."""
        api = Api(run(), [PASSED, LOST, PASSED])
        self.assertTrue(self.asked(api), msg="asked")
        self.assertEqual(api.calls.count(RERUN), 1, msg="one call")
        self.assertEqual([m for m, _ in api.calls].count("POST"), 1, msg="the only write")

    def test_a_real_failure_stays_red(self) -> None:
        """A job that ran and failed says something about the code."""
        self.assertFalse(self.asked(Api(run(), [PASSED, BROKEN])), msg="nothing is asked")

    def test_one_real_failure_beside_a_lost_job_stays_red(self) -> None:
        """Asking again would hide nothing, but waste machines."""
        self.assertFalse(self.asked(Api(run(), [BROKEN, LOST])), msg="the failure is real")

    def test_a_job_that_started_and_was_cancelled_stays_red(self) -> None:
        """A job over its time limit ends as cancelled, with a machine and steps."""
        timed_out = job("cancelled", started=True)
        self.assertFalse(self.asked(Api(run(), [timed_out, LOST])), msg="it ran and did not pass")

    def test_a_run_cancelled_by_a_newer_push_is_left_alone(self) -> None:
        """Its jobs look exactly like lost ones; only the run says that it was cancelled."""
        api = Api(run(conclusion="cancelled"), [PASSED, LOST])
        self.assertFalse(self.asked(api), msg="nothing is asked")

    def test_a_run_that_passed_is_left_alone(self) -> None:
        """Nothing to repeat."""
        self.assertFalse(self.asked(Api(run(conclusion="success"), [PASSED])), msg="nothing")

    def test_a_skipped_job_without_a_machine_is_not_a_lost_one(self) -> None:
        """A skipped job never has a machine."""
        skipped = job("skipped", started=False)
        self.assertFalse(self.asked(Api(run(), [skipped, PASSED])), msg="nothing was lost")

    def test_the_fourth_attempt_is_followed_by_one_more_and_the_fifth_by_none(self) -> None:
        """Five attempts at most."""
        fourth = Api(run(run_attempt=4), [LOST])
        self.assertTrue(self.asked(fourth, attempt=4), msg="attempt 5 is asked for")
        fifth = Api(run(run_attempt=5), [LOST])
        self.assertFalse(self.asked(fifth, attempt=5), msg="five attempts are the end")

    def test_a_run_that_was_already_asked_for_again_is_left_alone(self) -> None:
        """By hand, for example."""
        self.assertFalse(
            self.asked(Api(run(run_attempt=2, status="queued"), [LOST])), msg="someone was faster"
        )

    def test_a_newer_run_of_the_same_pull_request_branch_is_not_cancelled(self) -> None:
        """A re-run joins the concurrency group and would cancel the newer run."""
        newer = run(run_number=8, conclusion=None, status="in_progress")
        api = Api(run(), [LOST], others=[newer, run()])
        self.assertFalse(self.asked(api), msg="the newer run stays")
        listed = [path for _, path in api.calls if "/workflows/11/runs" in path]
        self.assertIn("branch=topic%2Fa%26b", listed[0], msg="the branch name is encoded")

    def test_the_same_branch_name_of_another_fork_does_not_count(self) -> None:
        """Its runs are in another group."""
        other = run(run_number=8, head_repository={"id": 6})
        self.assertTrue(self.asked(Api(run(), [LOST], others=[other, run()])), msg="asked")

    def test_a_newer_run_whose_fork_is_gone_does_not_count(self) -> None:
        """GitHub's schema allows no repository at all, for example after a fork was deleted."""
        gone = run(run_number=8, head_repository=None)
        self.assertTrue(self.asked(Api(run(), [LOST], others=[gone, run()])), msg="asked")

    def test_a_push_run_is_asked_for_even_when_a_newer_one_exists(self) -> None:
        """Runs on `main` each have their own group."""
        record = run(event="push")
        api = Api(record, [LOST], others=[run(event="push", run_number=8), record])
        self.assertTrue(self.asked(api), msg="asked")

    def test_a_job_list_that_is_not_whole_is_an_error(self) -> None:
        """An unread job may be the one that failed."""
        api = Api(run(), [LOST])
        api.total = 101
        with self.assertRaises(SystemExit, msg="a hidden job may have failed"):
            self.asked(api)
        self.assertNotIn(RERUN, api.calls, msg="nothing is asked")


class RequestTests(unittest.TestCase):
    """The one function that talks to GitHub; nothing here opens a connection."""

    def send(self, urlopen: mock.Mock) -> dict[str, Any]:
        """Send a re-run request through the script with `urlopen` replaced."""
        github = script()["github"]
        environment = {"GITHUB_API_URL": "https://api.invalid", "GH_TOKEN": "synthetic"}
        with (
            mock.patch.dict("os.environ", environment),
            mock.patch.object(urllib.request, "urlopen", urlopen),
        ):
            answer: dict[str, Any] = github("POST", "/repos/x")
        return answer

    def test_an_empty_answer_is_an_empty_record(self) -> None:
        """The re-run call answers 201 with no body."""
        urlopen = mock.Mock(return_value=io.BytesIO(b""))
        self.assertEqual(self.send(urlopen), {}, msg="no body")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.invalid/repos/x", msg="the address")
        self.assertEqual(request.get_method(), "POST", msg="the method")

    def test_a_refusal_ends_the_job_with_what_github_said(self) -> None:
        """A red run of this workflow must say why, not only a traceback."""
        body = io.BytesIO(b'{"message": "already running"}')
        refusal = urllib.error.HTTPError("u", 403, "Forbidden", mock.Mock(), body)
        self.addCleanup(refusal.close)
        with self.assertRaisesRegex(SystemExit, "POST /repos/x: .*403.*already running"):
            self.send(mock.Mock(side_effect=refusal))


if __name__ == "__main__":
    unittest.main()
