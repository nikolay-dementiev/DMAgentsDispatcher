"""The SDK's own files in a sandbox are read and written only when they are what it made."""

import contextlib
import errno
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agents_dispatcher.adapters.system import output_tail, seatbelt_confinement
from agents_dispatcher.adapters.system.output_tail import OutputTail
from agents_dispatcher.adapters.system.sandbox_files import open_in_sandbox
from tests.support.hard_timeout import HardTimeoutCase


class PlantedFileCase(HardTimeoutCase):
    """A sandbox with a log folder and a file of somebody else's."""

    def setUp(self) -> None:
        """Make both."""
        super().setUp()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.logs = self.root / "sandbox" / "logs"
        self.logs.mkdir(parents=True)
        self.foreign = self.root / "foreign"
        self.foreign.mkdir()
        (self.foreign / "stdout.txt").write_text("hunter2", encoding="utf-8")
        self.output = self.logs / "stdout.txt"

    def plant_link(self) -> None:
        """Make the output a link."""
        self.output.symlink_to(self.foreign / "stdout.txt")

    def plant_link_as_the_folder(self) -> None:
        """Make the log folder a link."""
        self.logs.rmdir()
        self.logs.symlink_to(self.foreign)

    def follow(self) -> str:
        """Return what the tail of the output hands on."""
        heard: list[str] = []
        OutputTail(self.output, heard.append, chunk_bytes=64).drain()
        return "".join(heard)


class OutputTailTests(PlantedFileCase):
    """What follows the output while the worker runs."""

    def test_a_link_is_refused(self) -> None:
        """Nothing of the file it names is handed on."""
        self.plant_link()
        with self.assertRaises(OSError, msg="refused"):
            self.follow()

    def test_a_link_as_the_log_folder_is_refused(self) -> None:
        """The same one step up."""
        self.plant_link_as_the_folder()
        with self.assertRaises(OSError, msg="refused"):
            self.follow()

    def test_a_pipe_is_refused_without_waiting_for_a_writer(self) -> None:
        """The hard timeout of the test is what a blocked open would meet."""
        os.mkfifo(self.output)
        with self.assertRaises(OSError, msg="refused"):
            self.follow()

    def test_a_refusal_is_told_once(self) -> None:
        """A watch looks many times a second; one note is enough."""
        self.plant_link()
        tail = OutputTail(self.output, lambda _text: None, chunk_bytes=64)
        with self.assertRaises(OSError, msg="told"):
            tail.pump()
        tail.pump()

    def test_a_failure_that_is_not_a_refusal_is_tried_again(self) -> None:
        """A full file table passes; what the worker said must not be lost with it."""
        self.output.write_text("said", encoding="utf-8")
        heard: list[str] = []
        tail = OutputTail(self.output, heard.append, chunk_bytes=64)
        busy = OSError(errno.EMFILE, "too many open files")
        with (
            mock.patch.object(output_tail, "open_in_sandbox", side_effect=busy),
            self.assertRaises(OSError, msg="told"),
        ):
            tail.pump()
        tail.drain()
        self.assertEqual(heard, ["said"], msg="followed on the next look")

    def test_a_pipe_is_told_once(self) -> None:
        """What was put in the file's place stays there."""
        os.mkfifo(self.output)
        tail = OutputTail(self.output, lambda _text: None, chunk_bytes=64)
        with self.assertRaises(OSError, msg="told"):
            tail.pump()
        tail.pump()

    def test_an_ordinary_file_is_followed(self) -> None:
        """The control."""
        self.output.write_text("said", encoding="utf-8")
        self.assertEqual(self.follow(), "said", msg="followed")


class OpenTests(PlantedFileCase):
    """The one way the SDK opens a file of its own there."""

    def test_a_link_as_the_sandbox_is_refused(self) -> None:
        """The first of the three names is not followed either."""
        self.output.write_text("said", encoding="utf-8")
        sandbox = self.root / "sandbox"
        sandbox.rename(self.root / "moved")
        sandbox.symlink_to(self.root / "moved")
        with self.assertRaises(OSError, msg="refused"):
            os.close(open_in_sandbox(self.output, os.O_RDONLY))

    def test_no_open_leaves_a_descriptor_behind(self) -> None:
        """The tail opens at every look, so a leak would end the supervisor after a while."""
        self.output.write_text("said", encoding="utf-8")
        os.mkfifo(self.logs / "pipe")
        (self.logs / "link").symlink_to(self.output)
        (self.root / "sandbox" / "linked").symlink_to(self.logs)
        paths = [self.output, *(self.logs / name for name in ("missing", "pipe", "link"))]
        paths.append(self.root / "sandbox" / "linked" / "stdout.txt")
        before = len(list(Path("/dev/fd").iterdir()))
        for path in paths * 20:
            with contextlib.suppress(OSError):
                os.close(open_in_sandbox(path, os.O_RDONLY))
        self.assertEqual(len(list(Path("/dev/fd").iterdir())), before, msg="all closed")


class NoteTests(PlantedFileCase):
    """What the supervisor says about its own faults."""

    def test_a_second_note_keeps_the_first(self) -> None:
        """Notes are added, never written over."""
        for text in ("first\n", "second\n"):
            seatbelt_confinement._note(self.logs, text)  # noqa: SLF001 - the one writer
        notes = (self.logs / "supervisor.txt").read_text(encoding="utf-8")
        self.assertEqual(notes, "first\nsecond\n", msg="both")

    def test_what_is_not_a_regular_file_is_refused(self) -> None:
        """A pipe read without waiting gives an empty answer, which would pass for no output."""
        for name, make in (("pipe", os.mkfifo), ("folder", os.mkdir)):
            path = self.logs / name
            make(path)
            with self.subTest(what=name), self.assertRaisesRegex(OSError, "not a regular file"):
                os.close(open_in_sandbox(path, os.O_RDONLY))


class SizeTests(PlantedFileCase):
    """The size that the output limit judges."""

    def size(self) -> int:
        """Return it."""
        return seatbelt_confinement._output_size(self.logs)  # noqa: SLF001 - the one rule

    def test_a_link_has_no_size_of_its_own(self) -> None:
        """A link to a large file does not end the run as too much output."""
        self.plant_link()
        self.assertEqual(self.size(), 0, msg="not counted")

    def test_an_ordinary_file_is_counted(self) -> None:
        """The control."""
        self.output.write_text("said", encoding="utf-8")
        self.assertEqual(self.size(), 4, msg="counted")


if __name__ == "__main__":
    unittest.main()
