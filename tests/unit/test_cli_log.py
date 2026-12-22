"""Tests of `agentsd log`: the object, the flags, the failures and the text view."""

import unittest

from agents_dispatcher.application.errors import UnknownRunError
from agents_dispatcher.application.log_read import (
    HeldRecord,
    LogAnswer,
    LogQueryError,
    LogUnreadableError,
    Problems,
)
from tests.support.cli_book import Book, invoke
from tests.support.cli_failure import failure_of
from tests.support.reply import reply_success
from tests.support.run_spies import RUN_ID

T0 = 1796203800.0  # 2026-12-02T09:30:00Z


def written(action: str = "cli.command", **members: object) -> dict[str, object]:
    """Return a record the way the writer makes it: all ten members, null ones present."""
    record: dict[str, object] = {
        "v": 1,
        "time_utc": "2026-12-02T09:30:05.250000Z",
        "time_local": "2026-12-02T10:30:05.250000+01:00",
        "kind": "action",
        "level": "info",
        "author": {"component": "cli", "pid": 4242},
        "action": action,
        "exec": None,
        "result": None,
        "data": {"command": "list"},
    }
    record.update(members)
    return record


def book_with(*records: dict[str, object], **changes: object) -> Book:
    """Return a book whose log holds `records`; `changes` replace answer members."""
    book = Book()
    held = tuple(
        HeldRecord(T0 + number, "cli", record, ("", 0), number, 100)
        for number, record in enumerate(records, start=1)
    )
    members: dict[str, object] = {
        "records": held,
        "truncated": False,
        "bytes_bound_hit": False,
        "damaged": Problems(),
        "unknown_version": Problems(),
        "notes": (),
        "files_listed": 1,
    }
    members.update(changes)
    book.log_reading.answer = LogAnswer(**members)  # type: ignore[arg-type]
    return book


class LogPayloadTests(unittest.TestCase):
    """What the object holds."""

    def test_it_prints_the_records_as_written_and_the_closed_set_of_members(self) -> None:
        """Records are not reshaped; the other members are the ones the schema names."""
        shown = reply_success(invoke(["log"], book_with(written())).stdout)
        self.assertEqual(
            sorted(shown),
            sorted(
                [
                    "records",
                    "count",
                    "limit",
                    "truncated",
                    "bytes_bound_hit",
                    "source",
                    "run_id",
                    "damaged",
                    "unknown_version",
                    "notes",
                ]
            ),
            "the members of the object",
        )
        self.assertEqual(shown["records"], [written()], "the record as it was written")
        self.assertEqual(
            (shown["count"], shown["limit"], shown["source"], shown["run_id"]),
            (1, 200, "daily", None),
            "count, limit, source and run",
        )

    def test_a_run_is_named_and_its_source_is_the_run(self) -> None:
        """`--run` changes the source and echoes the id."""
        shown = reply_success(invoke(["log", "--run", RUN_ID.value], book_with(written())).stdout)
        self.assertEqual((shown["source"], shown["run_id"]), ("run", RUN_ID.value), "the run")

    def test_problems_are_counted_with_their_places(self) -> None:
        """Damage and unknown versions are told, not dropped."""
        damaged, unknown = Problems(), Problems()
        damaged.add("agentsd-2026-12-02.log line 7")
        unknown.add("agentsd-2026-12-02.log line 9")
        book = book_with(written(), damaged=damaged, unknown_version=unknown, notes=("n",))
        shown = reply_success(invoke(["log"], book).stdout)
        self.assertEqual(
            shown["damaged"], {"count": 1, "where": ["agentsd-2026-12-02.log line 7"]}, "damaged"
        )
        self.assertEqual(shown["unknown_version"]["count"], 1, "unknown versions")
        self.assertEqual(shown["notes"], ["n"], "notes")

    def test_the_command_still_leaves_its_own_action_record_naming_the_run(self) -> None:
        """`cli.command` is written after the answer, with the run id."""
        book = book_with(written())
        invoke(["log", "--run", RUN_ID.value], book)
        ((action, data),) = book.actions.recorded
        self.assertEqual(action, "cli.command", "the action")
        self.assertEqual(data.get("run_id"), RUN_ID.value, "the run is named")


class LogArgumentTests(unittest.TestCase):
    """What the flags ask of the use case."""

    def test_every_flag_reaches_the_use_case(self) -> None:
        """Times become instants; the rest is as given."""
        book = book_with()
        invoke(
            [
                "log",
                "--run",
                RUN_ID.value,
                "--since",
                "2026-12-02T09:30:00Z",
                "--until",
                "2026-12-02T10:30:00+01:00",
                "--component",
                "supervisor",
                "--limit",
                "5",
            ],
            book,
        )
        self.assertEqual(
            book.log_reading.asked,
            [
                {
                    "run_id": RUN_ID.value,
                    "since": T0,
                    "until": T0,
                    "component": "supervisor",
                    "limit": 5,
                }
            ],
            "the question",
        )

    def test_a_time_without_a_zone_is_refused_with_exit_2_before_any_read(self) -> None:
        """A local guess is not an instant."""
        book = book_with()
        outcome = invoke(["log", "--since", "2026-12-02T09:30:00"], book)
        self.assertEqual(outcome.code, 2, "invalid input")
        self.assertEqual(failure_of(outcome.stdout)["code"], "INVALID_ARGUMENT", "the code")
        self.assertEqual(book.log_reading.asked, [], "nothing was read")

    def test_a_refusal_of_the_use_case_is_exit_2(self) -> None:
        """An empty window or a limit out of bounds."""
        book = book_with()
        book.log_reading.error = LogQueryError("the window is empty")
        outcome = invoke(["log"], book)
        self.assertEqual(outcome.code, 2, "invalid input")
        self.assertEqual(failure_of(outcome.stdout)["code"], "INVALID_ARGUMENT", "the code")


class LogFailureTests(unittest.TestCase):
    """The failures only this command has, and the one it shares."""

    def test_an_unreadable_file_is_log_unreadable_with_exit_1_naming_the_file(self) -> None:
        """The message carries the file."""
        book = book_with()
        book.log_reading.error = LogUnreadableError("cannot open /x/agentsd-2026-12-02.log: denied")
        outcome = invoke(["log"], book)
        self.assertEqual(outcome.code, 1, "a failure")
        error = failure_of(outcome.stdout)
        self.assertEqual(error["code"], "LOG_UNREADABLE", "the code")
        self.assertIn("agentsd-2026-12-02.log", error["message"], "the file is named")

    def test_an_unknown_run_is_exit_21(self) -> None:
        """No log file and no run in the store."""
        book = book_with()
        book.log_reading.error = UnknownRunError("no run")
        outcome = invoke(["log", "--run", RUN_ID.value], book)
        self.assertEqual(outcome.code, 21, "unknown run")
        self.assertEqual(failure_of(outcome.stdout)["code"], "UNKNOWN_RUN", "the code")


class LogTextTests(unittest.TestCase):
    """The view for a person: one record, one line, nothing that drives the terminal."""

    def test_one_record_is_one_line_with_the_local_time_the_level_and_the_component(self) -> None:
        """The local time keeps its offset so it can be pasted into `--since`."""
        text = invoke(["log", "--format", "text"], book_with(written())).stdout
        first = text.splitlines()[0]
        self.assertTrue(first.startswith("2026-12-02T10:30:05+01:00 info cli cli.command"), first)

    def test_control_characters_in_a_record_and_in_the_notes_are_escaped(self) -> None:
        """A worker's output must not reach the terminal as an escape sequence."""
        hostile = written(
            "process.end",
            result={"exit_code": 0, "excerpt": "\x1b[2J" + chr(0x202E) + "gone\x07"},
            data={"line": "\x1b]0;title\x07"},
        )
        book = book_with(hostile, notes=("bad \x1b[31m note",))
        text = invoke(["log", "--format", "text"], book).stdout
        for char in ("\x1b", "\x07", chr(0x202E)):
            self.assertNotIn(char, text, f"{char!r} must not reach the terminal")
        self.assertIn("\\x1b", text, "the escape is shown as text")

    def test_a_signal_and_an_exit_code_are_told_apart_and_a_cut_summary_is_marked(self) -> None:
        """Signal 15 is not exit 15, and a summary cut at the bound ends in a mark."""
        signalled = written("process.end", result={"signal": 15, "excerpt": "stopped"})
        exited = written("process.end", result={"exit_code": 15, "excerpt": "done"})
        long_data = written("tool.call", data={"detail": "x" * 400})
        text = invoke(["log", "--format", "text"], book_with(signalled, exited, long_data)).stdout
        lines = text.splitlines()
        self.assertIn("signal 15 stopped", lines[0], "a signal says so")
        self.assertIn("exit 15 done", lines[1], "an exit code says so")
        self.assertTrue(lines[2].endswith("..."), "a cut summary is marked")

    def test_a_process_whose_end_is_unknown_says_so(self) -> None:
        """Neither an exit code nor a signal was seen: no "None" reaches the reader."""
        lost = written("process.end", result={"exit_code": None, "signal": None, "excerpt": "lost"})
        text = invoke(["log", "--format", "text"], book_with(lost)).stdout
        self.assertIn("end unknown lost", text, "the missing status is said in words")

    def test_the_bound_that_cut_the_answer_is_named(self) -> None:
        """The byte bound is told, and a larger limit is never advised."""
        book = book_with(written(), truncated=True, bytes_bound_hit=True)
        text = invoke(["log", "--format", "text"], book).stdout
        self.assertIn("public.log_answer_bytes", text, "the setting that did it is named")
        self.assertNotIn("--limit", text, "no advice to raise the limit")


if __name__ == "__main__":
    unittest.main()
