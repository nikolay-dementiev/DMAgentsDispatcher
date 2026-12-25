"""The one rule for when something a run left may go: ages count only time the account was seen."""

import random
import unittest
from collections.abc import Sequence
from dataclasses import replace
from itertools import pairwise

from agents_dispatcher.domain import retention
from agents_dispatcher.domain.retention import (
    Ages,
    Because,
    DataKind,
    KeptReason,
    RunFacts,
    Sighting,
    Timeline,
    Verdict,
    gap_s,
    only_copy,
    sighting_due,
)
from agents_dispatcher.domain.routing import TaskMode
from agents_dispatcher.domain.run import RunState

DAY = 86400.0
END = 1000.0 * DAY
AGES = Ages(
    text_s=30 * DAY,
    diagnostics_s=7 * DAY,
    sandbox_s=7 * DAY,
    rescue_s=30 * DAY,
)
ENDED = RunFacts(
    state=RunState.TERMINAL,
    mode=TaskMode.WRITE,
    finished_at=END,
    released_at=None,
    absence_verified_at=None,
    result_branch="agentsd/result",
    kept_reason=None,
    folder_present=True,
)


def verified_age(since: float, seen: Sequence[Sighting]) -> float | None:
    """Return the age of what ended at `since`, over these rows."""
    return Timeline(seen).age_since(since)


def judge(
    kind: DataKind, facts: RunFacts, ages: Ages, seen: Sequence[Sighting], now: float
) -> Verdict:
    """Judge one kind of a run over these rows."""
    return retention.judge(kind, facts, ages, Timeline(seen), now)


def judge_file(
    written_at: float,
    first_seen: int | None,
    needed: float,
    seen: Sequence[Sighting],
    now: float,
) -> Verdict:
    """Judge a file over these rows."""
    return retention.judge_file(written_at, first_seen, needed, Timeline(seen), now)


def seen_at(wall_s: float, continuous_s: float, boot: str | None = "one") -> Sighting:
    """Return one sighting; `wall_s` is relative to the end of the run."""
    return Sighting(END + wall_s, boot, continuous_s)


def daily(days: int) -> list[Sighting]:
    """Return one sighting a day from the end of the run, in one boot."""
    return [seen_at(day * DAY, day * DAY) for day in range(days + 1)]


class VerifiedAgeTests(unittest.TestCase):
    """The sum of the gaps between sightings, in the order they were written."""

    def age(self, *seen: Sighting) -> float | None:
        """Return the age of what ended with the run."""
        return verified_age(END, seen)

    def test_without_a_sighting_nothing_has_an_age(self) -> None:
        """No clock reading alone ages anything."""
        self.assertIsNone(self.age(), msg="never seen")

    def test_in_one_boot_the_continuous_clock_counts_whatever_the_wall_says(self) -> None:
        """A week asleep, a clock a year ahead once, or ten times in a row."""
        week = self.age(seen_at(0, 100), seen_at(7 * DAY, 100 + 7 * DAY))
        self.assertEqual(week, 7 * DAY, msg="a week of sleep is a week")
        once = self.age(seen_at(0, 100), seen_at(365 * DAY, 160))
        self.assertEqual(once, 60.0, msg="one jumped row")
        jumps = [seen_at(number * 365 * DAY, 100.0 + number) for number in range(11)]
        self.assertEqual(self.age(*jumps), 10.0, msg="ten jumped rows")

    def test_a_clock_that_was_back_at_the_end_and_right_again_later(self) -> None:
        """The run ended under a clock years behind."""
        end = END - 2000 * DAY
        forced = Sighting(end, "one", 100.0)
        later = Sighting(END + DAY, "one", 100.0 + 3600)
        older = Sighting(END - DAY, "one", 50.0)
        self.assertEqual(verified_age(end, [older, forced, later]), 3600.0, msg="real time only")

    def test_after_a_reboot_with_a_right_clock(self) -> None:
        """The wall difference counts up to a day; the uptime counts when it is longer."""
        short = self.age(seen_at(0, 100), seen_at(3600, 60, "two"))
        self.assertEqual(short, 3600.0, msg="the wall difference")
        long = self.age(seen_at(0, 100), seen_at(30 * DAY, 60, "two"))
        self.assertEqual(long, DAY, msg="a day at most")
        up = self.age(seen_at(0, 100), seen_at(30 * DAY, 5 * DAY, "two"))
        self.assertEqual(up, 5 * DAY, msg="up that long since the earlier one")

    def test_after_a_reboot_with_a_wrong_clock(self) -> None:
        """Ahead by a year adds a day; behind adds only the uptime."""
        ahead = self.age(seen_at(0, 100), seen_at(365 * DAY, 60, "two"))
        self.assertEqual(ahead, DAY, msg="a day")
        behind = gap_s(seen_at(0, 100), seen_at(-365 * DAY, 60, "two"))
        self.assertEqual(behind, 60.0, msg="the uptime")
        restarted = self.age(seen_at(0, 100), seen_at(-365 * DAY, 60, "two"))
        self.assertEqual(restarted, 0.0, msg="a row not after the end: counted from there")

    def test_an_unknown_boot_leaves_only_the_wall_part(self) -> None:
        """The uptime proves nothing when the rows may be of one boot."""
        for first, second in (("one", None), (None, "one"), (None, None)):
            with self.subTest(first=first, second=second):
                rows = (seen_at(0, 100, first), seen_at(3600, 9 * DAY, second))
                self.assertEqual(self.age(*rows), 3600.0, msg="wall only")

    def test_an_end_counts_from_the_last_row_not_after_it(self) -> None:
        """Rows before that one belong to the time before the end."""
        rows = [seen_at(-2 * DAY, 0), seen_at(-10, 2 * DAY), seen_at(100, 2 * DAY + 110)]
        self.assertEqual(self.age(*rows), 110.0, msg="from the row just before the end")

    def test_a_run_that_ended_before_the_first_row_counts_from_it(self) -> None:
        """Older than the table of sightings: it goes, but not before its time from that row."""
        rows = (seen_at(30 * DAY, 10), seen_at(37 * DAY, 10 + 7 * DAY))
        self.assertEqual(self.age(*rows), 7 * DAY, msg="from the first row, not from the end")
        self.assertEqual(self.age(rows[0]), 0.0, msg="nothing has passed since it")

    def test_a_first_row_whose_wall_clock_was_a_year_ahead(self) -> None:
        """The wall time of that row plays no part in one boot."""
        rows = (seen_at(365 * DAY, 10), seen_at(2 * DAY, 10 + DAY))
        self.assertEqual(self.age(*rows), DAY, msg="what the continuous clock says")

    def test_an_end_in_the_future_has_age_zero(self) -> None:
        """It lies after the newest row."""
        self.assertEqual(verified_age(END + 99 * DAY, daily(5)), 0.0, msg="zero")

    def test_two_rows_with_the_same_time(self) -> None:
        """They add nothing to each other."""
        self.assertEqual(self.age(seen_at(0, 100), seen_at(0, 100)), 0.0, msg="nothing")


class SightingDueTests(unittest.TestCase):
    """When a new row is written."""

    def test_at_most_one_in_an_interval(self) -> None:
        """Measured as ages are."""
        last = seen_at(0, 100)
        self.assertTrue(sighting_due(None, last, 3600), msg="the first")
        self.assertFalse(sighting_due(last, seen_at(60, 160), 3600), msg="too soon")
        self.assertTrue(sighting_due(last, seen_at(3600, 3700), 3600), msg="due")

    def test_a_clock_that_was_set_forces_a_row(self) -> None:
        """Wall and continuous clock disagree by more than five minutes in one boot."""
        last = seen_at(0, 100)
        for wall in (60 + 301, 60 - 301):
            with self.subTest(wall=wall):
                self.assertTrue(sighting_due(last, seen_at(wall, 160), 3600), msg="set")
        self.assertFalse(sighting_due(last, seen_at(60 + 299, 160), 3600), msg="drift")


class SetBackTests(unittest.TestCase):
    """A wall clock that stands before the last row."""

    def test_any_step_back_forces_a_row(self) -> None:
        """Without the row, what ends now would count its age from an older one."""
        last = seen_at(7 * DAY, 100)
        for now in (seen_at(7 * DAY - 1, 160), seen_at(7 * DAY - 1, 60, "two")):
            with self.subTest(boot=now.boot_id):
                self.assertTrue(sighting_due(last, now, 3600), msg="forced")
        unknown = seen_at(7 * DAY - 1, 160, None)
        self.assertTrue(sighting_due(last, unknown, 3600), msg="forced, boot unknown")

    def test_an_end_under_that_clock_is_counted_from_its_own_row(self) -> None:
        """Set back by a minute after a row written a week after the one before."""
        rows = [seen_at(0, 100), seen_at(7 * DAY, 100 + 7 * DAY)]
        forced = seen_at(7 * DAY - 60, 100 + 7 * DAY + 10)
        end = forced.wall_s + 1
        self.assertEqual(verified_age(end, [*rows, forced]), 0.0, msg="just ended")
        self.assertEqual(verified_age(end, rows), 7 * DAY, msg="what the row prevents")


class OnlyCopyTests(unittest.TestCase):
    """Whether the folder is the only place the work still is."""

    def test_doubt_counts_as_the_only_copy(self) -> None:
        """A write task without a result branch whose folder is there."""
        lost = replace(ENDED, result_branch=None)
        for reason in (None, KeptReason.PROCESSES, KeptReason.NOT_DELIVERED, KeptReason.ORPHANED):
            with self.subTest(reason=reason):
                self.assertTrue(only_copy(replace(lost, kept_reason=reason)), msg="only copy")

    def test_what_is_not_the_only_copy(self) -> None:
        """Each condition flipped."""
        lost = replace(ENDED, result_branch=None, kept_reason=KeptReason.NOT_DELIVERED)
        cases = {
            "read task": replace(lost, mode=TaskMode.READ),
            "a branch": replace(lost, result_branch="agentsd/result"),
            "no folder": replace(lost, folder_present=False),
            "output unread": replace(lost, kept_reason=KeptReason.OUTPUT_UNREAD),
        }
        for name, facts in cases.items():
            with self.subTest(name):
                self.assertFalse(only_copy(facts), msg=name)


class JudgeTests(unittest.TestCase):
    """Goes or stays, and why."""

    def test_an_expired_folder_goes(self) -> None:
        """Seven days seen."""
        verdict = judge(DataKind.SANDBOX, ENDED, AGES, daily(7), END + 7 * DAY)
        self.assertEqual((verdict.removable, verdict.because), (True, Because.EXPIRED), msg="goes")

    def test_one_that_is_not_old_enough_says_when_at_the_earliest(self) -> None:
        """Two days are missing."""
        now = END + 5 * DAY
        verdict = judge(DataKind.SANDBOX, ENDED, AGES, daily(5), now)
        self.assertEqual(
            (verdict.removable, verdict.because, verdict.not_before),
            (False, Because.NOT_YET, now + 2 * DAY),
            msg="stays",
        )

    def test_what_keeps_a_run_whatever_its_age(self) -> None:
        """Each guard on its own."""
        now = END + 99 * DAY
        cases = {
            Because.QUARANTINED: replace(ENDED, state=RunState.QUARANTINED),
            Because.NOT_ENDED: replace(ENDED, state=RunState.RUNNING),
            Because.NO_END_TIME: replace(ENDED, finished_at=None),
            Because.ABSENCE_UNVERIFIED: replace(ENDED, released_at=END),
            Because.END_IN_FUTURE: replace(ENDED, finished_at=now + DAY),
        }
        for because, facts in cases.items():
            with self.subTest(because=because):
                verdict = judge(DataKind.SANDBOX, facts, AGES, daily(99), now)
                self.assertEqual((verdict.removable, verdict.because), (False, because), msg="kept")

    def test_an_account_never_seen_ages_nothing(self) -> None:
        """No row before the end."""
        verdict = judge(DataKind.SANDBOX, ENDED, AGES, [], END + 99 * DAY)
        self.assertEqual((verdict.removable, verdict.because), (False, Because.NO_AGE), msg="kept")

    def test_a_released_run_ages_from_the_look_that_found_it_gone(self) -> None:
        """Not from its end."""
        facts = replace(ENDED, released_at=END, absence_verified_at=END + 10 * DAY)
        verdict = judge(DataKind.SANDBOX, facts, AGES, daily(12), END + 12 * DAY)
        self.assertEqual(verdict.because, Because.NOT_YET, msg="two days old")

    def test_each_kind_has_its_own_time(self) -> None:
        """Ten days: folder and diagnostics go, the text stays."""
        for kind, expected in (
            (DataKind.SANDBOX, True),
            (DataKind.DIAGNOSTICS, True),
            (DataKind.TEXT, False),
        ):
            with self.subTest(kind=kind):
                verdict = judge(kind, ENDED, AGES, daily(10), END + 10 * DAY)
                self.assertEqual(verdict.removable, expected, msg="by its own time")

    def test_an_only_copy_waits_the_rescue_time_and_keeps_its_text(self) -> None:
        """Its raw output still goes after its own time."""
        facts = replace(ENDED, result_branch=None, kept_reason=KeptReason.NOT_DELIVERED)
        expected = {DataKind.SANDBOX: False, DataKind.DIAGNOSTICS: True}
        for kind, removable in expected.items():
            with self.subTest(kind=kind):
                verdict = judge(kind, facts, AGES, daily(10), END + 10 * DAY)
                self.assertEqual(verdict.removable, removable, msg="ten days")
        late = judge(DataKind.SANDBOX, facts, AGES, daily(30), END + 30 * DAY)
        self.assertTrue(late.removable, msg="thirty days")
        short = replace(AGES, text_s=DAY)
        text = judge(DataKind.TEXT, facts, short, daily(10), END + 10 * DAY)
        self.assertFalse(text.removable, msg="the report names where the work is")

    def test_an_only_copy_kept_forever(self) -> None:
        """The setting `forever`."""
        facts = replace(ENDED, result_branch=None)
        forever = replace(AGES, rescue_s=None)
        verdict = judge(DataKind.SANDBOX, facts, forever, daily(99), END + 99 * DAY)
        self.assertEqual((verdict.removable, verdict.because), (False, Because.FOREVER), msg="kept")


def numbered(rows: list[Sighting]) -> list[Sighting]:
    """Return the rows with the order numbers the store would give them, from 1."""
    return [replace(row, number=number) for number, row in enumerate(rows, start=1)]


class JudgeFileTests(unittest.TestCase):
    """A file's own time is verified by nobody: its age starts at the row after it was seen."""

    def verdict(
        self, written: float, first_seen: int | None, rows: list[Sighting], now: float
    ) -> tuple[bool, Because]:
        """Judge a file with a time of ninety days."""
        verdict = judge_file(written, first_seen, 90 * DAY, numbered(rows), now)
        return verdict.removable, verdict.because

    def test_a_file_seen_long_ago_and_old_by_the_wall_clock_goes(self) -> None:
        """Ninety verified days after the first row that followed it."""
        self.assertEqual(
            self.verdict(END - 1, 0, daily(91), END + 91 * DAY), (True, Because.EXPIRED), msg="goes"
        )

    def test_a_file_written_while_the_clock_was_behind_is_not_old(self) -> None:
        """A hundred days of rows, and a file whose own time lies two hundred days back."""
        rows = daily(100)
        now = END + 100 * DAY
        behind = now - 200 * DAY
        self.assertEqual(self.verdict(behind, 101, rows, now), (False, Because.NOT_YET), msg="new")
        self.assertEqual(
            self.verdict(behind, None, rows, now), (False, Because.NOT_YET), msg="not seen yet"
        )

    def test_the_row_that_stood_when_it_was_first_seen_does_not_count(self) -> None:
        """It can be a whole interval older than the file."""
        rows = [seen_at(0, 0), seen_at(89 * DAY, 89 * DAY), seen_at(91 * DAY, 91 * DAY)]
        self.assertEqual(
            self.verdict(END, 1, rows, END + 99 * DAY), (False, Because.NOT_YET), msg="two days"
        )

    def test_both_clocks_have_to_agree_that_it_is_old(self) -> None:
        """A wall clock a year ahead, and verified time without the wall clock."""
        ahead = self.verdict(END, 0, daily(1), END + 365 * DAY)
        self.assertEqual(ahead, (False, Because.NOT_YET), msg="not seen long enough")
        young = self.verdict(END, 0, daily(91), END + 10 * DAY)
        self.assertEqual(young, (False, Because.NOT_YET), msg="not old by the wall clock")

    def test_what_cannot_be_aged_stays(self) -> None:
        """No row at all, or a time in the future."""
        self.assertEqual(
            self.verdict(END, 0, [], END + 99 * DAY), (False, Because.NO_AGE), msg="none"
        )
        self.assertEqual(
            self.verdict(END + 2, 0, daily(99), END + 1),
            (False, Because.END_IN_FUTURE),
            msg="ahead",
        )

    def test_it_says_when_at_the_earliest(self) -> None:
        """The larger of the two times that are missing."""
        verdict = judge_file(END, 0, 90 * DAY, numbered(daily(30)), END + 30 * DAY)
        self.assertEqual(verdict.not_before, END + 90 * DAY, msg="sixty days on")


class SumOnceTests(unittest.TestCase):
    """The running sum gives what summing the gaps of each item alone gives."""

    def rows(self, dice: random.Random) -> list[Sighting]:
        """Return rows with reboots, unknown boots and a wall clock that jumps both ways."""
        rows, wall, continuous = [], END, 0.0
        for number in range(1, dice.randint(1, 30) + 1):
            wall += dice.choice((-9 * DAY, -5.0, 0.0, 60.0, DAY / 2, 3 * DAY))
            continuous += dice.choice((-500.0, 0.0, 60.0, DAY))
            boot = dice.choice(("one", "one", "two", None))
            rows.append(Sighting(wall, boot, max(0.0, continuous), number * 2))
        return rows

    def test_every_age_is_the_sum_of_the_gaps_from_its_row(self) -> None:
        """Both kinds of age against the definition, on random rows."""
        dice = random.Random(26)  # noqa: S311 - test data, the same on every run
        for _ in range(300):
            rows = self.rows(dice)
            timeline = Timeline(rows)
            for since in (*(row.wall_s for row in rows), END - 99 * DAY, END + 99 * DAY):
                before = [index for index, row in enumerate(rows) if row.wall_s <= since]
                start = before[-1] if before else 0
                wanted = sum(gap_s(*pair) for pair in pairwise(rows[start:]))
                self.assertAlmostEqual(timeline.age_since(since) or 0.0, wanted, msg=str(rows))
            for first_seen in range(rows[-1].number + 2):
                later = [row for row in rows if row.number > first_seen]
                wanted = sum(gap_s(*pair) for pair in pairwise(later))
                age = timeline.age_of_file(first_seen)
                self.assertAlmostEqual(age or 0.0, wanted, msg=f"{first_seen} {rows}")


if __name__ == "__main__":
    unittest.main()
