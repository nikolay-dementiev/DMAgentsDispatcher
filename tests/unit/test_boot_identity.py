"""Tests of the boot id: read without starting a process, never invented."""

import sys
import unittest
from pathlib import Path

from agents_dispatcher.adapters.system.boot_identity import SystemBootIdentity
from agents_dispatcher.adapters.system.work_log import LogIdentity, current_identity

UUID_TEXT = "6A1B2C3D-4E5F-4A6B-8C7D-9E0F1A2B3C4D"


class BootIdentityTests(unittest.TestCase):
    """What the source answers for each platform and for a source that gives nothing."""

    def test_macos_reads_the_boot_session_uuid_through_sysctl(self) -> None:
        """The value of `kern.bootsessionuuid`, nothing derived from the boot time."""
        asked: list[str] = []

        def sysctl(name: str) -> str | None:
            asked.append(name)
            return UUID_TEXT

        source = SystemBootIdentity("darwin", sysctl=sysctl, read_file=lambda _path: None)
        self.assertEqual(source.boot_id(), UUID_TEXT.lower(), msg="the uuid, lower case")
        self.assertEqual(asked, ["kern.bootsessionuuid"], msg="the right key, not kern.boottime")

    def test_linux_reads_the_kernel_boot_id_file(self) -> None:
        """`/proc/sys/kernel/random/boot_id`, trimmed."""
        paths: list[str] = []

        def read_file(path: str) -> str | None:
            paths.append(path)
            return f"{UUID_TEXT.lower()}\n"

        source = SystemBootIdentity("linux", sysctl=lambda _name: None, read_file=read_file)
        self.assertEqual(source.boot_id(), UUID_TEXT.lower(), msg="the trimmed id")
        self.assertEqual(paths, ["/proc/sys/kernel/random/boot_id"], msg="the file")

    def test_a_source_that_gives_nothing_is_none_never_a_made_up_value(self) -> None:
        """No sysctl answer, no file, an unknown platform and text that is no uuid."""
        nothing = SystemBootIdentity("darwin", sysctl=lambda _n: None, read_file=lambda _p: None)
        self.assertIsNone(nothing.boot_id(), msg="macOS without an answer")
        self.assertIsNone(
            SystemBootIdentity(
                "linux", sysctl=lambda _n: None, read_file=lambda _p: None
            ).boot_id(),
            msg="Linux without the file",
        )
        self.assertIsNone(
            SystemBootIdentity(
                "freebsd", sysctl=lambda _n: UUID_TEXT, read_file=lambda _p: UUID_TEXT
            ).boot_id(),
            msg="an unknown platform",
        )
        self.assertIsNone(
            SystemBootIdentity(
                "darwin", sysctl=lambda _n: "not-a-uuid", read_file=lambda _p: None
            ).boot_id(),
            msg="text that is not a uuid",
        )

    @unittest.skipUnless(sys.platform == "darwin", "reads the real macOS sysctl")
    def test_the_real_macos_value_is_a_uuid_and_the_same_on_two_reads(self) -> None:
        """No process is started to read it."""
        first = SystemBootIdentity(sys.platform).boot_id()
        self.assertIsNotNone(first, msg="the machine gives a boot session uuid")
        self.assertEqual(len(first or ""), 36, msg="uuid text")
        self.assertEqual(SystemBootIdentity(sys.platform).boot_id(), first, msg="stable")

    def test_the_identity_of_a_process_carries_the_boot_id(self) -> None:
        """Every record this process writes names the boot it ran in."""
        identity = current_identity("cli")
        self.assertIsInstance(identity, LogIdentity, msg="an identity")
        self.assertEqual(
            identity.boot_id, SystemBootIdentity(sys.platform).boot_id(), msg="the boot id"
        )
        self.assertTrue(Path(sys.executable).exists(), msg="sanity")


if __name__ == "__main__":
    unittest.main()
