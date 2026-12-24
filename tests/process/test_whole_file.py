"""A file a test waits for appears whole, however slowly its writer is."""

import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests.support.hard_timeout import HardTimeoutCase
from tests.support.whole_file import python_writer

WAIT_S = 20.0
SLOW_S = 0.5


class WholeFileTests(HardTimeoutCase):
    """The writer is held between opening the file and writing to it."""

    def setUp(self) -> None:
        """Name the file in a folder of its own."""
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "written"

    def read_as_soon_as_it_exists(self, argv: list[str]) -> str:
        """Start the writer and read the file the moment it is there."""
        writer = subprocess.Popen(argv)  # noqa: S603 - argv array built by the test
        self.addCleanup(writer.wait)
        self.addCleanup(writer.kill)
        deadline = time.monotonic() + WAIT_S
        while not self.path.exists():
            self.assertLess(time.monotonic(), deadline, msg="the writer never made the file")
            time.sleep(0.01)
        return self.path.read_text(encoding="utf-8")

    def test_the_file_of_a_slow_python_writer_is_whole_when_it_appears(self) -> None:
        """A reader never sees it empty."""
        slow = f"import time; time.sleep({SLOW_S})"
        code = python_writer(repr(str(self.path)), "'4242'", before_write=slow)
        self.assertEqual(
            self.read_as_soon_as_it_exists([sys.executable, "-c", code]), "4242", msg="whole"
        )


if __name__ == "__main__":
    unittest.main()
