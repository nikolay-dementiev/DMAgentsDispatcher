"""Removes a folder a worker has written in, whatever it left on its own files.

A worker may leave folders without write permission (the Go module cache does), immutable flags
and access lists. All three are on files the user owns, so the SDK can take them away again.
Only what lies inside the folder is changed, and no link is followed.
"""

import ctypes
import ctypes.util
import os
import shutil
import stat
import sys
from pathlib import Path

_ACL_TYPE_EXTENDED = 0x100


def remove_tree(root: Path) -> None:
    """Remove `root`; open it up and try once more when something in it refuses.

    The error of the second attempt is raised, with what could not be changed as its notes.
    """
    try:
        shutil.rmtree(root)
    except OSError:
        refused = _open_up(root)
        try:
            shutil.rmtree(root)
        except OSError as error:
            for text in refused:
                error.add_note(text)
            raise


def _open_up(root: Path) -> list[str]:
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
                    folders.append(path)
                    continue
                status = entry.stat(follow_symlinks=False)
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


def _free(path: Path, refused: list[str], *, folder: bool) -> None:
    """Take the access list and the flags off `path`; let the owner use a folder again."""
    # An immutable entry keeps its access list, and an access list can keep the flags.
    steps = [_drop_access_list, _drop_flags, _drop_access_list]
    if folder:
        steps.append(_open_folder)
    failures = []
    for step in steps:
        try:
            step(path)
        except OSError as error:
            failures.append(str(error))
    refused.extend(dict.fromkeys(failures))


def _open_folder(path: Path) -> None:
    """Give the owner read, write and search on a folder."""
    mode = stat.S_IMODE(path.lstat().st_mode)
    if mode & stat.S_IRWXU != stat.S_IRWXU:
        path.chmod(mode | stat.S_IRWXU, follow_symlinks=False)


def _drop_flags(path: Path) -> None:
    """Clear the flags of `path` itself; only macOS has them."""
    if sys.platform == "darwin" and path.lstat().st_flags:
        os.chflags(path, 0, follow_symlinks=False)


def _drop_access_list(path: Path) -> None:
    """Replace the access list of `path` itself by an empty one; only macOS is handled."""
    if sys.platform == "darwin":
        libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        libc.acl_init.restype = ctypes.c_void_p
        libc.acl_set_link_np.argtypes = (ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p)
        libc.acl_free.argtypes = (ctypes.c_void_p,)
        empty = libc.acl_init(0)
        if empty is None:
            raise OSError(ctypes.get_errno(), "no memory for an access list", str(path))
        try:
            if libc.acl_set_link_np(os.fsencode(path), _ACL_TYPE_EXTENDED, empty) != 0:
                code = ctypes.get_errno()
                raise OSError(code, os.strerror(code), str(path))
        finally:
            libc.acl_free(empty)
