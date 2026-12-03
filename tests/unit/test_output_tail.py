"""Tests of the tail of a growing output file: each byte is delivered once, in order."""

import tempfile
import unittest
from pathlib import Path

from agents_dispatcher.adapters.system.output_tail import OutputTail

CHUNK = 4


class OutputTailTests(unittest.TestCase):
    """What the sink is given as the file grows."""

    def setUp(self) -> None:
        """Make a path in a temporary folder and a tail over it with a small bound."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / "stdout.txt"
        self.got: list[str] = []
        self.tail = OutputTail(self.path, self.got.append, chunk_bytes=CHUNK)

    def append(self, data: bytes) -> None:
        """Add bytes to the end of the file, creating it when needed."""
        with self.path.open("ab") as handle:
            handle.write(data)

    def test_a_file_that_does_not_exist_yet_gives_nothing(self) -> None:
        """The worker may not have written a byte; that is not a fault."""
        self.tail.pump()
        self.assertEqual(self.got, [], msg="nothing to deliver, nothing raised")

    def test_new_bytes_are_delivered_once_and_in_order(self) -> None:
        """A second look without growth delivers nothing; growth delivers only the new part."""
        self.append(b"abc")
        self.tail.pump()
        self.tail.pump()
        self.append(b"de")
        self.tail.pump()
        self.assertEqual("".join(self.got), "abcde", msg="every byte once, in order")
        self.assertEqual(len(self.got), 2, msg="the idle look delivered nothing")

    def test_a_look_reads_at_most_the_bound_and_the_drain_reads_the_rest(self) -> None:
        """A flood of output cannot make one scan of the watch long."""
        self.append(b"0123456789")
        self.tail.pump()
        self.assertEqual("".join(self.got), "0123", msg="one look is bounded")
        self.tail.drain()
        self.assertEqual("".join(self.got), "0123456789", msg="the drain delivers everything left")

    def test_a_character_cut_between_two_looks_is_not_damaged(self) -> None:
        """The two bytes of one character may arrive in different looks."""
        data = "é".encode()
        self.append(data[:1])
        self.tail.pump()
        self.append(data[1:])
        self.tail.pump()
        self.assertEqual("".join(self.got), "é", msg="the character is whole")

    def test_a_character_the_file_ends_in_the_middle_of_is_given_at_the_final_drain(self) -> None:
        """The last text of the file is the file's own: it is not dropped for being cut short."""
        self.append("é".encode()[:1])
        self.tail.drain()
        self.assertEqual("".join(self.got), "\ufffd", msg="the cut character is not lost")

    def test_without_a_sink_the_file_is_never_read(self) -> None:
        """A worker whose calls cannot be read costs nothing per scan."""
        self.append(b"abc")
        quiet = OutputTail(self.path, None, chunk_bytes=CHUNK)
        quiet.pump()
        quiet.drain()
        self.assertEqual(self.got, [], msg="no sink, no delivery")


if __name__ == "__main__":
    unittest.main()
