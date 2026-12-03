"""Tests of the work-log record: the fields decision L1 names, in one JSON line."""

import json
import unittest
from datetime import UTC, datetime, timedelta, timezone

from agents_dispatcher.adapters.system.log_record import (
    RecordAuthor,
    RecordExec,
    RecordKind,
    RecordLevel,
    RecordResult,
    build_record,
)

EPOCH_S = 1796236205.123456
EAST = timezone(timedelta(hours=2))
AUTHOR = RecordAuthor(
    component="cli",
    process_name="agentsd",
    pid=4101,
    process_start=1796236200.5,
    boot_id="B1",
    run_id=None,
    provider=None,
    model=None,
    caller="cli",
)


def record(**changes: object) -> dict[str, object]:
    """Build one record from the defaults of these tests and return its parsed line."""
    arguments: dict[str, object] = {
        "now_s": EPOCH_S,
        "zone": EAST,
        "kind": RecordKind.ACTION,
        "level": RecordLevel.INFO,
        "author": AUTHOR,
        "action": "route.decision",
    }
    arguments.update(changes)
    line = build_record(**arguments)  # type: ignore[arg-type]
    parsed: dict[str, object] = json.loads(line)
    return parsed


class RecordShapeTests(unittest.TestCase):
    """Which fields a record has, and what an inapplicable one holds."""

    def test_a_record_has_exactly_the_decided_fields_in_a_fixed_order(self) -> None:
        """Version, both times, kind, level, author, action, what ran, the result, the data."""
        self.assertEqual(
            list(record()),
            [
                "v",
                "time_utc",
                "time_local",
                "kind",
                "level",
                "author",
                "action",
                "exec",
                "result",
                "data",
            ],
            msg="the members and their order",
        )

    def test_the_author_has_every_field_l1_names(self) -> None:
        """Component, process name, pid, start time, boot id, run, provider, model, caller."""
        self.assertEqual(
            list(record()["author"]),  # type: ignore[call-overload]
            [
                "component",
                "process_name",
                "pid",
                "process_start",
                "boot_id",
                "run_id",
                "provider",
                "model",
                "caller",
            ],
            msg="the author members and their order",
        )

    def test_a_field_that_does_not_apply_is_null_and_never_invented(self) -> None:
        """No run, no provider, no exec, no result: null, with an empty data object."""
        shown = record()
        author = shown["author"]
        self.assertIsNone(author["run_id"], msg="no run id")  # type: ignore[index]
        self.assertIsNone(author["provider"], msg="no provider")  # type: ignore[index]
        self.assertIsNone(shown["exec"], msg="nothing was executed")
        self.assertIsNone(shown["result"], msg="no result yet")
        self.assertEqual(shown["data"], {}, msg="no data")

    def test_the_record_is_one_line_even_when_a_value_holds_a_newline(self) -> None:
        """A newline in a value is escaped, so one record is one line."""
        line = build_record(
            now_s=EPOCH_S,
            zone=EAST,
            kind=RecordKind.ACTION,
            level=RecordLevel.INFO,
            author=AUTHOR,
            action="route.decision",
            data={"note": "first\nsecond\r\nthird"},
        )
        self.assertNotIn("\n", line, msg="no line feed")
        self.assertNotIn("\r", line, msg="no carriage return")

    def test_the_kind_and_the_level_are_written_by_name(self) -> None:
        """The words, not numbers."""
        shown = record(kind=RecordKind.PROCESS_END, level=RecordLevel.ERROR)
        self.assertEqual(shown["kind"], "process_end", msg="the kind")
        self.assertEqual(shown["level"], "error", msg="the level")


class RecordTimeTests(unittest.TestCase):
    """Both times name one instant, and the local one carries its zone."""

    def test_utc_and_local_name_the_same_instant(self) -> None:
        """Parsed back, the two times are equal."""
        shown = record()
        utc = datetime.fromisoformat(str(shown["time_utc"]))
        local = datetime.fromisoformat(str(shown["time_local"]))
        self.assertEqual(utc, local, msg="one instant")
        self.assertEqual(utc.timestamp(), EPOCH_S, msg="the instant that was given")

    def test_the_utc_time_ends_in_z_and_the_local_time_has_its_offset(self) -> None:
        """`...Z` and `...+02:00`, to the microsecond."""
        shown = record()
        self.assertTrue(str(shown["time_utc"]).endswith("Z"), msg="UTC is marked")
        self.assertTrue(str(shown["time_local"]).endswith("+02:00"), msg="the offset is shown")
        self.assertEqual(
            datetime.fromisoformat(str(shown["time_local"])).utcoffset(),
            timedelta(hours=2),
            msg="the zone is the display zone",
        )

    def test_the_local_time_follows_the_zone_it_was_given(self) -> None:
        """UTC as the display zone gives a zero offset, not the machine's."""
        shown = record(zone=UTC)
        local = datetime.fromisoformat(str(shown["time_local"]))
        self.assertEqual(local.utcoffset(), timedelta(0), msg="the display zone, not the host")


class RecordExecTests(unittest.TestCase):
    """What was executed: the argument vector, the folder and the names of the environment."""

    def test_the_environment_is_written_as_sorted_names_and_never_as_values(self) -> None:
        """A value, even a secret-looking one, never reaches the line."""
        executed = RecordExec.from_environment(
            argv=("codex", "exec"),
            cwd="/work/run-1",
            environment={"TOKEN_X": "s3cr3t-value", "HOME": "/home/x", "AGENTSD_RUN_ID": "r1"},
        )
        line = build_record(
            now_s=EPOCH_S,
            zone=EAST,
            kind=RecordKind.PROCESS_START,
            level=RecordLevel.INFO,
            author=AUTHOR,
            action="process.worker",
            exec_part=executed,
        )
        shown = json.loads(line)["exec"]
        self.assertEqual(
            shown["env_names"], ["AGENTSD_RUN_ID", "HOME", "TOKEN_X"], msg="sorted names"
        )
        self.assertEqual(shown["argv"], ["codex", "exec"], msg="the argument vector")
        self.assertEqual(shown["cwd"], "/work/run-1", msg="the working directory")
        for value in ("s3cr3t-value", "/home/x"):
            self.assertNotIn(value, line, msg=f"the value {value!r} is not in the line")


class RecordResultTests(unittest.TestCase):
    """How a process ended."""

    def test_a_result_holds_the_decided_members(self) -> None:
        """Exit code or signal, duration, output size and hash, and the excerpt."""
        result = RecordResult(
            exit_code=0,
            signal=None,
            duration_s=41.2,
            output_bytes=18233,
            output_sha256="ab" * 32,
            excerpt="done",
        )
        shown = record(kind=RecordKind.PROCESS_END, result=result)["result"]
        self.assertEqual(
            shown,
            {
                "exit_code": 0,
                "signal": None,
                "duration_s": 41.2,
                "output_bytes": 18233,
                "output_sha256": "ab" * 32,
                "excerpt": "done",
            },
            msg="the result members",
        )


if __name__ == "__main__":
    unittest.main()
