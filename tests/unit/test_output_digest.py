"""Tests of describing an output by size, hash and head without holding all of it."""

import hashlib
import io
import tempfile
import unittest
from pathlib import Path

from agents_dispatcher.adapters.system.log_excerpt import digest_of, digest_stream, result_of_output
from agents_dispatcher.application.ports import DIGEST_HEAD_BYTES

CHUNK = 4096


class OutputDigestTests(unittest.TestCase):
    """What a digest says about an output, and how much of it is read at once."""

    def setUp(self) -> None:
        """Make a folder for the output files."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)

    def test_a_file_larger_than_the_chunk_is_described_whole_but_read_in_chunks(self) -> None:
        """The size and hash are those of everything; no single read is larger than the chunk."""
        data = bytes(range(256)) * 2000  # 512000 bytes, many chunks
        reads: list[int] = []

        class Counting(io.BytesIO):
            def read(self, size: int | None = -1) -> bytes:
                reads.append(-1 if size is None else size)
                return super().read(size)

        digest = digest_stream(Counting(data), CHUNK)
        self.assertEqual(digest.size, len(data), msg="the size of the whole file")
        self.assertEqual(digest.sha256, hashlib.sha256(data).hexdigest(), msg="the whole hash")
        self.assertEqual(digest.head, data[:DIGEST_HEAD_BYTES], msg="only the head is kept")
        self.assertTrue(all(0 < size <= CHUNK for size in reads), msg="every read is bounded")

    def test_a_digest_of_bytes_agrees_with_the_digest_of_the_same_file(self) -> None:
        """One way of describing an output, whether it came from memory or from disk."""
        data = b"hello " * 50000
        path = self.folder / "out"
        path.write_bytes(data)
        with path.open("rb") as handle:
            self.assertEqual(digest_of(data), digest_stream(handle, 1000), msg="the same")

    def test_an_output_that_could_not_be_read_claims_no_size_hash_or_excerpt(self) -> None:
        """A missing reading is not an empty output."""
        result = result_of_output(
            exit_code=0, signal=None, duration_s=1.0, output=None, excerpt_bytes=10, patterns=()
        )
        self.assertEqual(
            (result.output_bytes, result.output_sha256, result.excerpt),
            (None, None, None),
            msg="nothing is claimed",
        )


if __name__ == "__main__":
    unittest.main()
