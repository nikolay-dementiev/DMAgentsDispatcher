"""Removes a folder a worker has written in, whatever it left on its own files.

A worker may leave folders without write permission (the Go module cache does), immutable flags
and access lists. All three are on files the user owns, so they can be taken away again. That is
done by a confined script: a link swapped in while it walks cannot lead it out of the folder.
"""

import shutil
import sys
from pathlib import Path

from agents_dispatcher.adapters.system import tree_unlock
from agents_dispatcher.application.errors import ProcessStartError
from agents_dispatcher.application.ports import ProcessSpec, ProcessStarter

UNLOCKER = tree_unlock.__file__
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
# Everything may be read; only what is in the folder may be changed.
_PROFILE = (
    "(version 1)(allow default)(deny file-write*)"
    '(allow file-write* (subpath (param "ROOT")) (literal "/dev/null"))'
)
_UNLOCK_S = 600.0


def remove_tree(root: Path, starter: ProcessStarter) -> None:
    """Remove `root`; unlock it and try once more when something in it refuses.

    The error of the second attempt is raised, with what could not be changed as its notes.
    """
    try:
        shutil.rmtree(root)
    except OSError:
        refused = _unlock(root, starter)
        try:
            shutil.rmtree(root)
        except OSError as error:
            for text in refused:
                error.add_note(text)
            raise


def _unlock(root: Path, starter: ProcessStarter) -> tuple[str, ...]:
    """Run the unlocking script, allowed to write below `root` only; return what refused."""
    folder = str(root.parent.resolve() / root.name)
    spec = ProcessSpec(
        component="workspace",
        argv=(
            SANDBOX_EXEC,
            "-D",
            f"ROOT={folder}",
            "-p",
            _PROFILE,
            sys.executable,
            "-I",
            "-S",
            "-B",
            UNLOCKER,
            folder,
        ),
        timeout_s=_UNLOCK_S,
    )
    try:
        result = starter.run(spec)
    except ProcessStartError as error:
        return (f"the folder could not be unlocked: {error}",)
    said = result.stdout.decode("utf-8", errors="replace").splitlines()
    if result.returncode != 0:
        last = result.stderr.decode("utf-8", errors="replace").strip().splitlines()[-1:]
        said.append(f"unlocking ended with {result.returncode}: {' '.join(last)}")
    return tuple(said)
