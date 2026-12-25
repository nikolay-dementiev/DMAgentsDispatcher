"""Opens the SDK's own files in a sandbox, beside which an untrusted worker has run."""

import errno
import os
import stat
from pathlib import Path

PRIVATE_FILE_MODE = 0o600
_FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def open_in_sandbox(path: Path, flags: int) -> int:
    """Return a descriptor of `<sandbox>/<folder>/<file>`, or raise `OSError`.

    None of the three is followed when it is a link, and the file must be a regular one. The open
    never waits: a named pipe put in the file's place would otherwise hold the caller for ever.
    """
    sandbox = os.open(path.parent.parent, _FOLDER)
    try:
        folder = os.open(path.parent.name, _FOLDER, dir_fd=sandbox)
    finally:
        os.close(sandbox)
    try:
        descriptor = os.open(
            path.name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, PRIVATE_FILE_MODE, dir_fd=folder
        )
    finally:
        os.close(folder)
    try:
        _require_regular(descriptor, path)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _require_regular(descriptor: int, path: Path) -> None:
    """Refuse what is not a regular file: a pipe, a device or a folder."""
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        raise OSError(errno.EINVAL, "not a regular file", str(path))
