"""A failure raised by `start` after the run was stored carries the run id, whatever its type."""

import unittest
from collections.abc import Callable
from dataclasses import dataclass
from typing import NoReturn

from agents_dispatcher.application.errors import (
    InputTooLargeError,
    LaunchError,
    LaunchLostError,
    NoProviderEligibleError,
    RunStoreError,
    StartCancelledError,
    StartFailedAfterAcceptError,
    StartInterruptedError,
)
from agents_dispatcher.application.failures import describe
from agents_dispatcher.application.ports import RunSnapshot
from agents_dispatcher.domain.routing import Rejected
from agents_dispatcher.domain.run import RunId
from tests.support.routing import REFUSED
from tests.support.run_spies import RUN_ID
from tests.unit.test_start_run import SPEC, Rig, make_rig

STORE_GONE = "the store is gone"


def fail_with(fake: object, method: str, error: BaseException) -> None:
    """Make one method of a fake raise this."""

    def fail(*_args: object, **_kwargs: object) -> NoReturn:
        raise error

    setattr(fake, method, fail)


def _break_find(rig: Rig, call: int, *, vanish: bool = False) -> None:
    """Make the given read of the run fail, or find nothing."""
    original = rig.book.find
    seen: list[RunId] = []

    def find(run_id: RunId) -> RunSnapshot | None:
        seen.append(run_id)
        if len(seen) != call:
            return original(run_id)
        if vanish:
            return None
        raise RunStoreError(STORE_GONE)

    rig.book.find = find  # type: ignore[method-assign]


def _claim_wait_unreadable() -> Rig:
    rig = make_rig()
    _break_find(rig, 1)
    return rig


def _unclaimed_run_cannot_be_closed() -> Rig:
    rig = make_rig()
    rig.launcher.error = LaunchError("cannot start the supervisor: no such file")
    fail_with(rig.book, "finish_unclaimed", RunStoreError(STORE_GONE))
    return rig


def _claimed_run_unreadable() -> Rig:
    rig = make_rig()
    rig.launcher.claims_at_once = True
    _break_find(rig, 2)
    return rig


def _claimed_run_vanished() -> Rig:
    rig = make_rig()
    rig.launcher.claims_at_once = True
    _break_find(rig, 2, vanish=True)
    return rig


def _launcher_breaks_unexpectedly() -> Rig:
    rig = make_rig()
    fail_with(rig.launcher, "launch", OSError("too many open files"))
    return rig


@dataclass(frozen=True)
class Site:
    """One place after the accept where a start can fail, and what it fails with there."""

    name: str
    build: Callable[[], Rig]
    cause: type[Exception]


SITES = (
    Site("the claim wait cannot read the run", _claim_wait_unreadable, RunStoreError),
    Site("an unclaimed run cannot be closed", _unclaimed_run_cannot_be_closed, RunStoreError),
    Site("a claimed run cannot be read", _claimed_run_unreadable, RunStoreError),
    Site("no supervisor takes the run over", make_rig, LaunchLostError),
    Site("a claimed run vanished", _claimed_run_vanished, LaunchLostError),
    Site("the launcher breaks unexpectedly", _launcher_breaks_unexpectedly, OSError),
    Site(
        "the caller is interrupted",
        lambda: make_rig(interrupt_at_sleep=1),
        StartInterruptedError,
    ),
)


class AfterTheAcceptTests(unittest.TestCase):
    """Every failure of the takeover names the run it left behind."""

    def test_every_failure_after_the_accept_carries_the_run_id_and_its_cause(self) -> None:
        """The caller reads the id from the value; the failure it describes is unchanged."""
        for site in SITES:
            with self.subTest(site.name):
                rig = site.build()
                with self.assertRaises(StartFailedAfterAcceptError) as caught:
                    rig.start.start(SPEC)
                wrapper = caught.exception
                self.assertEqual(len(rig.book.accepted), 1, msg="the run was stored")
                self.assertEqual(wrapper.run_id, RUN_ID, msg="the id is carried")
                self.assertIs(type(wrapper.cause), site.cause, msg="the failure is kept")
                if site.cause is StartInterruptedError:
                    self.assertIsInstance(
                        wrapper.__cause__, KeyboardInterrupt, msg="chained to the interrupt"
                    )
                else:
                    self.assertIs(wrapper.__cause__, wrapper.cause, msg="chained to the failure")
                self.assertEqual(str(wrapper), str(wrapper.cause), msg="same message")
                self.assertEqual(describe(wrapper), describe(wrapper.cause), msg="same failure")

    def test_a_failure_that_already_carries_the_run_is_not_wrapped_twice(self) -> None:
        """`describe` unwraps one level only."""
        inner = StartFailedAfterAcceptError(RUN_ID, RunStoreError(STORE_GONE))
        rig = make_rig()
        fail_with(rig.launcher, "launch", inner)
        with self.assertRaises(StartFailedAfterAcceptError) as caught:
            rig.start.start(SPEC)
        self.assertIs(caught.exception, inner, msg="passed on as it is")
        self.assertIsInstance(caught.exception.cause, RunStoreError, msg="one level")

    def test_a_process_exit_is_not_wrapped(self) -> None:
        """Only failures and the interrupt name the run; an exit stays an exit."""
        rig = make_rig()
        fail_with(rig.launcher, "launch", SystemExit(7))
        with self.assertRaises(SystemExit):
            rig.start.start(SPEC)


class BeforeTheAcceptTests(unittest.TestCase):
    """No run exists, so there is nothing to name."""

    def assert_unwrapped(
        self, rig: Rig, expected: type[Exception], *, cancel: bool = False
    ) -> None:
        """Start and expect exactly this failure, with no run stored."""
        with self.assertRaises(expected) as caught:
            rig.start.start(SPEC, (lambda: True) if cancel else None)
        self.assertIs(type(caught.exception), expected, msg="not wrapped")
        self.assertEqual(rig.book.accepted, [], msg="no run was stored")

    def test_the_input_bound_a_rejection_and_a_cancellation_stay_as_they_are(self) -> None:
        """The three refusals a caller meets most often."""
        self.assert_unwrapped(make_rig(input_bytes=1), InputTooLargeError)
        rejected = make_rig()
        rejected.router.decision = Rejected((REFUSED,), task_type=None)
        self.assert_unwrapped(rejected, NoProviderEligibleError)
        self.assert_unwrapped(make_rig(), StartCancelledError, cancel=True)

    def test_a_store_that_fails_to_accept_the_run_names_none(self) -> None:
        """The accept did not return, so the caller is not told that a run exists."""
        rig = make_rig()
        fail_with(rig.book, "accept", RunStoreError(STORE_GONE))
        self.assert_unwrapped(rig, RunStoreError)


if __name__ == "__main__":
    unittest.main()
