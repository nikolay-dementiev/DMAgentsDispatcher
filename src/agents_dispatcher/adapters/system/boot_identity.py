"""The identity of the current boot, read without starting a process.

macOS gives it as the `kern.bootsessionuuid` sysctl, which changes on every boot (the boot time
does not identify a boot, a clock change moves it). Linux gives it as a file. Any other platform,
or a source that answers with something that is not a UUID, gives `None`: an id is never made up.
"""

import ctypes
import ctypes.util
import uuid
from collections.abc import Callable
from pathlib import Path

MACOS_KEY = "kern.bootsessionuuid"
LINUX_FILE = "/proc/sys/kernel/random/boot_id"
_BUFFER_BYTES = 128


def _read_sysctl(name: str) -> str | None:
    """Return the text value of a sysctl, or None when this machine has none by that name."""
    library = ctypes.util.find_library("c")
    if library is None:
        return None
    libc = ctypes.CDLL(library, use_errno=True)
    buffer = ctypes.create_string_buffer(_BUFFER_BYTES)
    size = ctypes.c_size_t(_BUFFER_BYTES)
    if libc.sysctlbyname(name.encode(), buffer, ctypes.byref(size), None, 0) != 0:
        return None
    return buffer.value.decode("ascii", errors="replace")


def _read_file(path: str) -> str | None:
    """Return the text of a file, or None when it cannot be read."""
    try:
        return Path(path).read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError):
        return None


class SystemBootIdentity:
    """Answers the boot id of this machine for the platform it is built for."""

    def __init__(
        self,
        platform: str,
        *,
        sysctl: Callable[[str], str | None] = _read_sysctl,
        read_file: Callable[[str], str | None] = _read_file,
    ) -> None:
        """Remember the platform name (`sys.platform`) and the two ways to read the machine."""
        self._platform = platform
        self._sysctl = sysctl
        self._read_file = read_file

    def boot_id(self) -> str | None:
        """Return the boot id as lower-case UUID text, or None when the platform gives none."""
        if self._platform == "darwin":
            text = self._sysctl(MACOS_KEY)
        elif self._platform.startswith("linux"):
            text = self._read_file(LINUX_FILE)
        else:
            return None
        if text is None:
            return None
        try:
            return str(uuid.UUID(text.strip()))
        except ValueError:
            return None
