"""Takes off a folder whatever keeps its entries from being removed: flags, access lists, modes.

A stand-alone script that `tree_removal` runs under `sandbox-exec`, so that the kernel, not this
code, keeps every change inside the folder. Standard library only. What refused is printed, one
line each.
"""

import ctypes
import ctypes.util
import os
import stat
import sys
import uuid
from pathlib import Path

_ACL_TYPE_EXTENDED = 0x100
# A folder found at a longer path is moved up, so that no path below it grows past the limit.
_LONG_PATH_BYTES = 512
_TOLD = 10


def unlock(root: Path) -> list[str]:
    """Free every entry below `root` and `root` itself; return what refused."""
    refused: list[str] = []
    _free(root, refused, folder=True)
    folders = [root]
    # A file with several names is the worker's own only when all of them are in the folder.
    linked: dict[tuple[int, int], list[tuple[Path, int, bool]]] = {}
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
                link = entry.is_symlink()
                status = _status(path, refused, link=link)
            except OSError as error:
                refused.append(str(error))
                continue
            if status.st_nlink == 1:
                _free(path, refused, folder=False, link=link)
            else:
                key = (status.st_dev, status.st_ino)
                linked.setdefault(key, []).append((path, status.st_nlink, link))
    for names in linked.values():
        path, count, link = names[0]
        if len(names) == count:
            _free(path, refused, folder=False, link=link)
    return refused


def _status(path: Path, refused: list[str], *, link: bool) -> os.stat_result:
    """Return the status of `path`; an access list that hides it is taken off first."""
    try:
        return path.lstat()
    except PermissionError:
        _free(path, refused, folder=False, link=link)
        return path.lstat()


def _brought_up(folder: Path, root: Path) -> Path:
    """Return where `folder` is to be read: moved below `root` when its path is long."""
    if len(os.fsencode(folder)) <= _LONG_PATH_BYTES:
        return folder
    return folder.rename(root / f"deep-{uuid.uuid4().hex}")


def _free(path: Path, refused: list[str], *, folder: bool, link: bool = False) -> None:
    """Take the flags and the access list off `path`; let the owner use a folder again."""
    failures = []
    # The flags first: the access list of an immutable entry cannot be changed.
    try:
        _drop_flags(path)
    except OSError as error:
        failures.append(str(error))
    try:
        _drop_access_list(path, link=link)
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


def _drop_access_list(path: Path, *, link: bool) -> None:
    """Replace the access list of `path` itself by an empty one; only macOS is handled.

    `acl_set_link_np` is refused when the list denies reading attributes or security, so it is
    used for a link only.
    """
    if sys.platform == "darwin":
        libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        libc.acl_init.restype = ctypes.c_void_p
        set_list = libc.acl_set_link_np if link else libc.acl_set_file
        set_list.argtypes = (ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p)
        libc.acl_free.argtypes = (ctypes.c_void_p,)
        empty = libc.acl_init(0)
        if empty is None:
            raise OSError(ctypes.get_errno(), "no memory for an access list", str(path))
        try:
            if set_list(os.fsencode(path), _ACL_TYPE_EXTENDED, empty) != 0:
                code = ctypes.get_errno()
                raise OSError(code, os.strerror(code), str(path))
        finally:
            libc.acl_free(empty)


def main(arguments: list[str]) -> None:
    """Unlock the folder named by the one argument and print what refused."""
    for text in unlock(Path(arguments[0]))[:_TOLD]:
        sys.stdout.write(f"{text}\n")


if __name__ == "__main__":
    main(sys.argv[1:])
