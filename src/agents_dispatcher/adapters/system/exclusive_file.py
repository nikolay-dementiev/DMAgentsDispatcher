"""Creates a file that must not exist yet: atomic, owner-only, and never an overwrite."""

import os
import uuid
from pathlib import Path

from agents_dispatcher.application.settings import SettingsFileExistsError, SettingsFileWriteError

FILE_MODE = 0o600
FOLDER_MODE = 0o700


def create_new_file(path: str, text: str, *, below: str) -> None:
    """Write `text` to `path` only if nothing is there; make missing folders below `below`.

    The text goes to a temporary file in the same folder, is flushed to disk, and is then linked
    to its name. A link fails when anything is at that name, a dangling link included, so two
    creators never both win and a reader never sees half a file. Every folder this makes is
    owner-only; a folder that exists is never changed.
    """
    target = Path(path)
    root = Path(below)
    if root not in target.parents or ".." in target.parts:
        message = f"cannot create {path}: it is not below {below}"
        raise SettingsFileWriteError(message)
    temporary = target.parent / f".{target.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        _publish(target, temporary, text, root)
    except (SettingsFileExistsError, SettingsFileWriteError) as error:
        leftover = _remove(temporary)
        if leftover is None:
            raise
        message = f"{error}; {leftover}"
        raise type(error)(message) from error
    leftover = _remove(temporary)
    if leftover is not None:
        message = f"created {path} but {leftover}"
        raise SettingsFileWriteError(message)


def _publish(target: Path, temporary: Path, text: str, root: Path) -> None:
    """Make the folders, write the temporary file and link it to the target's name."""
    try:
        _make_folders(target.parent, root)
        _write_temporary(temporary, text)
    except OSError as error:
        message = f"cannot create {target}: {error}"
        raise SettingsFileWriteError(message) from error
    try:
        os.link(temporary, target)
    except FileExistsError as error:
        message = f"{target} already exists; it was left as it is"
        raise SettingsFileExistsError(message) from error
    except OSError as error:
        message = f"cannot create {target}: {error}"
        raise SettingsFileWriteError(message) from error


def _make_folders(folder: Path, root: Path) -> None:
    """Make the missing folders from `root` down to `folder`, each owner-only."""
    missing: list[Path] = []
    current = folder
    while current != root and not current.exists():
        missing.append(current)
        current = current.parent
    for item in reversed(missing):
        try:
            item.mkdir(mode=FOLDER_MODE)
        except FileExistsError:
            if not item.is_dir():  # another creator made the folder first; a file is a failure
                raise


def _write_temporary(temporary: Path, text: str) -> None:
    """Write and flush the text to a new owner-only file that nobody else could have made."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    descriptor = os.open(temporary, flags, FILE_MODE)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())


def _remove(temporary: Path) -> str | None:
    """Remove the temporary file; say what is left behind when it cannot be removed."""
    try:
        temporary.unlink()
    except FileNotFoundError:
        return None
    except OSError as error:
        return f"the temporary file {temporary} could not be removed: {error}"
    return None
