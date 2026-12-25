"""The folders of a run that processes are attributed by."""

from pathlib import Path


def run_folders(sandbox: Path) -> tuple[str, str]:
    """Return the real paths of the sandbox and the worktree, resolving nothing below the run area.

    The worker may have left a link as either of them; followed, it would take whatever it names
    for the run's own, and the processes there would be ended with the run.
    """
    literal = sandbox.parent.resolve() / sandbox.name
    return str(literal), str(literal / "worktree")
