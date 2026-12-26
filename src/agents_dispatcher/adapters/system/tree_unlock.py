"""Takes off a folder whatever keeps its entries from being removed: flags, access lists, modes.

A stand-alone script that `tree_removal` runs under `sandbox-exec`, so that the kernel, not this
code, keeps every change inside the folder. Standard library only. What refused is printed, one
line each.
"""

import ctypes
import ctypes.util
import functools
import os
import stat
import struct
import sys
import uuid
from pathlib import Path

# From <sys/attr.h> and <sys/kauth.h>.
_ATTRIBUTE_GROUPS = 5
_EXTENDED_SECURITY = 0x00400000
_NO_FOLLOW = 0x1
_SECURITY_MAGIC = 0x012CC16D
_SECURITY_BYTES = 44
_NO_ACCESS_LIST = 0xFFFFFFFF
# A folder found at a longer path is moved up, so that no path below it grows past the limit.
_LONG_PATH_BYTES = 512
_TOLD = 10


def unlock(root: Path) -> list[str]:
    """Free every entry below `root` and `root` itself; return what refused."""
    refused: list[str] = []
    _free(root, refused, folder=True)
    folders = [root]
    # A file with several names is the worker's own only when all of them are in the folder.
    linked: dict[tuple[int, int], list[tuple[Path, int]]] = {}
    while folders:
        try:
            with os.scandir(folders.pop()) as scanned:
                entries = list(scanned)
        except OSError as error:
            refused.append(str(error))
            continue
        for entry in entries:
            path = Path(entry.path)
            try:
                if entry.is_dir(follow_symlinks=False):
                    _free(path, refused, folder=True)
                    folders.append(_brought_up(path, root))
                    continue
                status = _status(path, refused)
            except OSError as error:
                refused.append(str(error))
                continue
            if status.st_nlink == 1:
                _free(path, refused, folder=False)
            else:
                key = (status.st_dev, status.st_ino)
                linked.setdefault(key, []).append((path, status.st_nlink))
    for names in linked.values():
        path, count = names[0]
        if len(names) == count:
            _free(path, refused, folder=False)
    return refused


def _status(path: Path, refused: list[str]) -> os.stat_result:
    """Return the status of `path`; an access list that hides it is taken off first.

    That happens before its names can be counted: such a second name of a user's file would lose
    the list. A confined worker cannot make one.
    """
    try:
        return path.lstat()
    except PermissionError:
        _free(path, refused, folder=False)
        return path.lstat()


def _brought_up(folder: Path, root: Path) -> Path:
    """Return where `folder` is to be read: moved below `root` when its path is long."""
    if len(os.fsencode(folder)) <= _LONG_PATH_BYTES:
        return folder
    return folder.rename(root / f"deep-{uuid.uuid4().hex}")


def _free(path: Path, refused: list[str], *, folder: bool) -> None:
    """Take the flags and the access list off `path`; let the owner use a folder again."""
    failures = []
    # The flags first: the access list of an immutable entry cannot be changed.
    try:
        _drop_flags(path)
    except OSError as error:
        failures.append(str(error))
    try:
        _drop_access_list(path)
    except OSError as error:
        failures.append(str(error))
    if folder:
        try:
            _open_folder(path)
        except OSError as error:
            failures.append(str(error))
    refused.extend(failures)


def _open_folder(path: Path) -> None:
    """Give the owner read, write and search on a folder."""
    mode = stat.S_IMODE(path.lstat().st_mode)
    if mode & stat.S_IRWXU != stat.S_IRWXU:
        path.chmod(mode | stat.S_IRWXU, follow_symlinks=False)


def _drop_flags(path: Path) -> None:
    """Clear the flags of `path` itself, without reading them: a list may hide them."""
    if sys.platform == "darwin":
        os.chflags(path, 0, follow_symlinks=False)


@functools.cache
def _c_library() -> ctypes.CDLL:
    """Return the C library, loaded once for all entries, with `setattrlist` declared."""
    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    libc.setattrlist.argtypes = (
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_uint,
    )
    return libc


def _drop_access_list(path: Path) -> None:
    """Take the access list off `path` itself, a link included; only macOS is handled.

    `setattrlist` needs no right that a list can deny, unlike the `acl_*` calls.
    """
    if sys.platform == "darwin":
        libc = _c_library()
        # One attribute, the security descriptor: its offset and length, then the descriptor.
        request = struct.pack("=HHIIIII", _ATTRIBUTE_GROUPS, 0, _EXTENDED_SECURITY, 0, 0, 0, 0)
        value = struct.pack("=iI", 8, _SECURITY_BYTES) + struct.pack(
            "=I32sII", _SECURITY_MAGIC, bytes(32), _NO_ACCESS_LIST, 0
        )
        if libc.setattrlist(os.fsencode(path), request, value, len(value), _NO_FOLLOW) != 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), str(path))


def main(arguments: list[str]) -> None:
    """Unlock the folder named by the one argument and print what refused."""
    for text in unlock(Path(arguments[0]))[:_TOLD]:
        sys.stdout.write(f"{text}\n")


if __name__ == "__main__":
    main(sys.argv[1:])
