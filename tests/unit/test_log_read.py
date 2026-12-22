"""Tests of the reading rules of the work log: times, filters, the last N, the byte bound."""

import json
import unittest
from datetime import datetime
from unittest import mock

from agents_dispatcher.adapters.system.work_log_decoding import LineVerdict, decode_line
from agents_dispatcher.application import log_read
from agents_dispatcher.application.log_read import (
    MAX_PLACES,
    Collector,
    DecodedRecord,
    LogQuery,
    LogQueryError,
    Problems,
    parse_instant,
)

T0 = 1796203800.0  # 2026-12-02T09:30:00Z


def line(seconds: float, component: str = "cli", version: int = 1) -> bytes:
    """Return one record line stamped `seconds` after T0 (synthetic values)."""
    whole = int(seconds)
    micro = round((seconds - whole) * 1_000_000)
    stamp = f"2026-12-02T09:{30 + whole // 60:02d}:{whole % 60:02d}.{micro:06d}Z"
    record = {
        "v": version,
        "time_utc": stamp,
        "time_local": "2026-12-02T10:30:00.000000+01:00",
        "kind": "action",
        "level": "info",
        "exec": None,
        "result": None,
        "data": {},
        "author": {"component": component},
        "action": "x",
    }
    return json.dumps(record).encode()


def query(**changes: object) -> LogQuery:
    """Return a query with the usual bounds, overridden by `changes`."""
    base: dict[str, object] = {
        "limit": 3,
        "since": None,
        "until": None,
        "component": None,
        "run_id": None,
        "answer_bytes": 1_000_000,
    }
    base.update(changes)
    return LogQuery(**base)  # type: ignore[arg-type]


def feed(collector: Collector, *items: tuple[float, str], order: tuple[str, int] = ("", 0)) -> None:
    """Offer one synthetic record per `(seconds, component)` of `items`."""
    for number, (seconds, component) in enumerate(items, start=1):
        raw = line(seconds, component)
        decoded = decode_line(raw)
        if not isinstance(decoded, DecodedRecord):
            raise TypeError(decoded)
        collector.offer(decoded, order, number, len(raw))


def seconds_of(collector: Collector) -> list[float]:
    """Return the held records as seconds after T0, oldest first."""
    return [round(item.time - T0, 6) for item in collector.result()]


class ParseInstantTests(unittest.TestCase):
    """Times given on the command line."""

    def test_zulu_and_offset_name_the_same_instant(self) -> None:
        """`Z` and `+01:00` are both accepted and read as instants."""
        self.assertEqual(parse_instant("2026-12-02T09:30:00Z"), T0, "Z is UTC")
        self.assertEqual(parse_instant("2026-12-02T10:30:00+01:00"), T0, "an offset is applied")

    def test_a_time_without_a_zone_is_refused(self) -> None:
        """A local guess is not an instant."""
        with self.assertRaises(LogQueryError, msg="no zone"):
            parse_instant("2026-12-02T09:30:00")

    def test_the_pure_arithmetic_agrees_with_the_calendar_library(self) -> None:
        """Leap days, century years, negative offsets and fractions give the library's seconds."""
        for text in (
            "1970-01-01T00:00:00Z",
            "2000-02-29T12:00:00Z",
            "2100-03-01T00:00:00+00:00",
            "2024-12-31T23:59:59.123456-05:30",
            "2026-03-01T00:00:00.5+14:00",
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    parse_instant(text),
                    datetime.fromisoformat(text).timestamp(),
                    f"{text} is the same instant",
                )

    def test_dates_that_do_not_exist_are_refused(self) -> None:
        """A day past the end of its month, a leap day of a common year, an hour of 24."""
        for text in (
            "2026-02-29T00:00:00Z",
            "2100-02-29T00:00:00Z",
            "2026-04-31T00:00:00Z",
            "2026-12-02T24:00:00Z",
            "2026-12-02T09:60:00Z",
            "2026-12-02T09:30:00+24:00",
        ):
            with self.subTest(text=text), self.assertRaises(LogQueryError, msg=text):
                parse_instant(text)

    def test_garbage_is_refused(self) -> None:
        """Anything else that is not ISO 8601 is refused with a message."""
        for text in ("", "yesterday", "2026-13-40T00:00:00Z"):
            with self.subTest(text=text), self.assertRaises(LogQueryError, msg=text):
                parse_instant(text)


class DecodeTests(unittest.TestCase):
    """One line is one record, judged alone."""

    def test_a_record_gives_its_time_and_component(self) -> None:
        """The members the filters need are read; the record is kept whole."""
        decoded = decode_line(line(5, "supervisor"))
        if not isinstance(decoded, DecodedRecord):
            raise TypeError(decoded)
        self.assertEqual(decoded.time, T0 + 5, "the time of the record")
        self.assertEqual(decoded.component, "supervisor", "the author component")
        self.assertEqual(decoded.record["action"], "x", "the record is kept as it was written")

    def test_what_is_not_a_record_is_damaged(self) -> None:
        """Not JSON, not an object, bad bytes, no time, a time without a zone."""
        cases = {
            "text": b"not json",
            "list": b"[1]",
            "bytes": b"\xff\xfe",
            "no time": b'{"v":1}',
            "no zone": b'{"v":1,"time_utc":"2026-12-02T09:30:00"}',
            "no version": b'{"time_utc":"2026-12-02T09:30:00Z"}',
            "deep": b"[" * 100000,
        }
        for name, raw in cases.items():
            with self.subTest(name=name):
                self.assertIs(decode_line(raw), LineVerdict.DAMAGED, f"{name} is damaged")

    def test_a_version_one_line_that_the_answer_schema_would_refuse_is_damaged(self) -> None:
        """Missing members, a wrong type and a member nobody declared: none is shown."""
        whole = json.loads(line(1))
        for name, broken in (
            ("a missing member", {k: v for k, v in whole.items() if k != "kind"}),
            ("a wrong type", {**whole, "level": 3}),
            ("an unknown member", {**whole, "extra": 1}),
        ):
            with self.subTest(name=name):
                self.assertIs(
                    decode_line(json.dumps(broken).encode()), LineVerdict.DAMAGED, f"{name} damaged"
                )

    def test_numbers_json_cannot_carry_make_the_line_damaged(self) -> None:
        """NaN, Infinity and a number beyond a float would break the frame that carries them."""
        whole = json.dumps(json.loads(line(1)))
        for name, text in (
            ("NaN", whole.replace('"data": {}', '"data": {"x": NaN}')),
            ("Infinity", whole.replace('"data": {}', '"data": {"x": Infinity}')),
            ("1e999", whole.replace('"data": {}', '"data": {"x": 1e999}')),
        ):
            with self.subTest(name=name):
                self.assertIs(decode_line(text.encode()), LineVerdict.DAMAGED, f"{name} damaged")

    def test_another_version_is_told_apart_from_damage(self) -> None:
        """A record of a version this reader does not know is not damaged."""
        self.assertIs(
            decode_line(line(1, version=2)), LineVerdict.UNKNOWN_VERSION, "version 2 is unknown"
        )


class CollectorTests(unittest.TestCase):
    """What is kept, in which order, and when the answer is cut."""

    def test_the_window_includes_since_and_excludes_until(self) -> None:
        """`since <= time < until`."""
        collector = Collector(query(limit=10, since=T0 + 2, until=T0 + 4))
        feed(collector, (1, "a"), (2, "a"), (3, "a"), (4, "a"), (5, "a"))
        self.assertEqual(seconds_of(collector), [2, 3], "since is kept, until is not")

    def test_the_component_must_match_exactly(self) -> None:
        """No prefix and no case folding."""
        collector = Collector(query(limit=10, component="cli"))
        feed(collector, (1, "cli"), (2, "cli2"), (3, "CLI"), (4, "cli"))
        self.assertEqual(seconds_of(collector), [1, 4], "only the exact component")

    def test_the_last_n_are_kept_and_truncation_is_told_at_n_plus_one(self) -> None:
        """Exactly N matches are not truncated; N + 1 are, and the oldest goes."""
        exact = Collector(query(limit=3))
        feed(exact, (1, "a"), (2, "a"), (3, "a"))
        self.assertEqual(seconds_of(exact), [1, 2, 3], "N records are all kept")
        self.assertFalse(exact.truncated, "exactly N matches are not truncated")
        over = Collector(query(limit=3))
        feed(over, (1, "a"), (2, "a"), (3, "a"), (4, "a"))
        self.assertEqual(seconds_of(over), [2, 3, 4], "the last N, oldest first")
        self.assertTrue(over.truncated, "N + 1 matches are truncated")

    def test_equal_times_keep_the_older_file_first_then_the_line_order(self) -> None:
        """A tie is broken by the file's age, then by the position in the file."""
        collector = Collector(query(limit=10))
        feed(collector, (1, "new-file"), order=("", 0))
        feed(collector, (1, "old-file"), order=("", -1))
        self.assertEqual(
            [item.component for item in collector.result()],
            ["old-file", "new-file"],
            "the file with the higher rotation number is older",
        )

    def test_the_byte_bound_drops_the_oldest_and_says_so(self) -> None:
        """What is held never passes the bound; the cause is named."""
        size = len(line(1))
        collector = Collector(query(limit=10, answer_bytes=size * 2))
        feed(collector, (1, "a"), (2, "a"), (3, "a"))
        self.assertEqual(seconds_of(collector), [2, 3], "the oldest record is left out")
        self.assertTrue(collector.truncated, "the answer is truncated")
        self.assertTrue(collector.bytes_bound_hit, "the byte bound is named as the cause")

    def test_the_extra_record_is_not_counted_against_the_byte_bound(
        self,
    ) -> None:
        """Two records fit the bound and the limit; the third only proves older ones exist."""
        size = len(line(1))
        collector = Collector(query(limit=2, answer_bytes=size * 2))
        feed(collector, (1, "a"), (2, "a"), (3, "a"))
        self.assertEqual(seconds_of(collector), [2, 3], "the two newest are shown")
        self.assertTrue(collector.truncated, "an older record exists")
        self.assertFalse(collector.bytes_bound_hit, "the limit cut it, not the bytes")

    def test_a_record_older_than_a_full_answer_is_not_inserted(self) -> None:
        """Once full, an older record changes nothing and costs no scan."""
        collector = Collector(query(limit=1))
        feed(collector, (5, "a"), (6, "a"), (1, "a"))
        self.assertEqual(seconds_of(collector), [6], "the newest only")
        self.assertTrue(collector.truncated, "older ones exist")

    def test_the_byte_bound_is_not_blamed_once_the_limit_took_over(self) -> None:
        """Two large records pass the bound early; small newer ones then fill the limit."""
        big = len(line(1)) + 200
        collector = Collector(query(limit=2, answer_bytes=big + 50))
        for seconds in (1, 2):
            raw = line(seconds, "a")
            decoded = decode_line(raw)
            assert isinstance(decoded, DecodedRecord)  # noqa: S101 - narrows the type
            collector.offer(decoded, ("", 0), int(seconds), big)
        feed(collector, (3, "a"), (4, "a"))
        self.assertEqual(seconds_of(collector), [3, 4], "the limit's two newest are shown")
        self.assertTrue(collector.truncated, "older ones were left out")
        self.assertFalse(collector.bytes_bound_hit, "the limit cut the answer, not the bytes")

    def test_finding_the_place_of_a_record_does_not_walk_the_held_ones(self) -> None:
        """Older records arriving after newer ones cost a logarithm of the held count each."""
        counted = [0]
        real_key = log_read._key  # noqa: SLF001 - the ordering rule under test

        def counting(held: object) -> object:
            counted[0] += 1
            return real_key(held)  # type: ignore[arg-type]

        collector = Collector(query(limit=2000, answer_bytes=10**9))
        with mock.patch.object(log_read, "_key", counting):
            for number in range(4000, 2000, -1):
                feed(collector, (number / 100_000, "a"))
        self.assertLess(counted[0], 100_000, "a walk past every held record would be millions")

    def test_a_line_nested_beyond_what_can_be_written_back_is_damaged(self) -> None:
        """Deep nesting can load and still break the printer; the line is counted, not shown."""
        whole = json.loads(line(1))
        whole["data"] = {"deep": json.loads("[" * 150 + "]" * 150)}
        self.assertIs(
            decode_line(json.dumps(whole).encode()), LineVerdict.DAMAGED, "nesting is bounded"
        )

    def test_a_file_changed_exactly_at_since_may_hold_the_first_record(self) -> None:
        """The window includes `since`, so a file last changed at that instant is read."""
        self.assertTrue(Collector(query(since=T0)).wants(T0), "equal times are inside the window")

    def test_a_count_cut_alone_does_not_name_the_byte_bound(self) -> None:
        """The two causes are told apart."""
        collector = Collector(query(limit=1))
        feed(collector, (1, "a"), (2, "a"))
        self.assertFalse(collector.bytes_bound_hit, "the limit cut it, not the bytes")

    def test_a_file_is_read_only_when_it_may_hold_something_newer(self) -> None:
        """Once full, a file whose last change is before the oldest held record is skipped."""
        collector = Collector(query(limit=1, since=T0 + 1))
        self.assertTrue(collector.wants(T0 + 10), "nothing held: every file may be read")
        self.assertFalse(collector.wants(T0 + 0.5), "a file last changed before `since` is skipped")
        feed(collector, (5, "a"), (6, "a"))
        self.assertTrue(collector.wants(T0 + 5), "a file changed at the oldest held time is read")
        self.assertFalse(collector.wants(T0 + 4.9), "a file changed before it is not")


class ProblemsTests(unittest.TestCase):
    """The places of damaged lines are bounded, their number is not."""

    def test_places_are_capped_and_the_count_is_whole(self) -> None:
        """More than `MAX_PLACES` places keep the first ones and the true count."""
        problems = Problems()
        for number in range(MAX_PLACES + 5):
            problems.add(f"f line {number}")
        self.assertEqual(problems.count, MAX_PLACES + 5, "every problem is counted")
        self.assertEqual(len(problems.where), MAX_PLACES, "the places are bounded")


if __name__ == "__main__":
    unittest.main()
