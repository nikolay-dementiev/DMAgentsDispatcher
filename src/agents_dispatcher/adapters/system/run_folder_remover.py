"""Removes a run folder, its worktree record, its lock and the inspector's left-over scratch.

The folder and the record go through the one removal Git workspaces already use, so no link is
followed and nobody else's record is touched.
"""

import stat
from pathlib import Path

from agents_dispatcher.adapters.system.git_workspace import GitWorkspace
from agents_dispatcher.adapters.system.run_owner_lock import FileRunOwners, OwnerLockError
from agents_dispatcher.adapters.system.storage_inventory import INSPECT_FOLDER, SCRATCH_PREFIX
from agents_dispatcher.adapters.system.tree_removal import remove_tree
from agents_dispatcher.application.errors import (
    ProcessStartError,
    WorkLogError,
    WorkspaceError,
)
from agents_dispatcher.application.ports import ProcessStarter
from agents_dispatcher.domain.run import RunId


def _there(path: Path) -> bool:
    """Say whether something is at `path`; an error other than its absence is raised."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _repository_gone(repo: Path) -> bool:
    """Say whether no repository is at `repo` any more: no folder, or no `.git` here or above.

    Only absence counts. A repository that Git refuses (its owner, its config, a permission) is
    there, and its record is still to be removed.
    """
    try:
        folder = stat.S_ISDIR(repo.stat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return True
    return not folder or not any(_there(above / ".git") for above in (repo, *repo.parents))


class DiskFolderRemover:
    """A `FolderRemover` over the run area of one account."""

    def __init__(self, run_area: str, starter: ProcessStarter, owners: FileRunOwners) -> None:
        """Keep the run area, the starter of Git calls and the owner locks."""
        self._run_area = run_area
        self._starter = starter
        self._owners = owners

    def remove_folder(self, run_id: RunId, repo: str) -> bool:
        """Remove the run's folder, record and lock; False while a process holds the run.

        The folder goes first and needs neither the repository nor Git. When the record cannot
        be looked for after that, the lock file stays, so the next cleanup finds the run.
        """
        try:
            if self._owners.owner_alive(run_id):
                return False
            ownership = self._owners.hold(run_id)
        except OwnerLockError as error:
            raise WorkspaceError(str(error)) from error
        try:
            sandbox = Path(self._run_area, run_id.sandbox_name)
            self._remove_tree_of(sandbox)
            self._forget(sandbox, repo, run_id)
            self._owners.discard(run_id)
        except OwnerLockError as error:
            raise WorkspaceError(str(error)) from error
        finally:
            ownership.release()
        return True

    def _remove_tree_of(self, sandbox: Path) -> None:
        """Remove the folder of a run; a link in its place is never followed."""
        if not _there(sandbox):
            return
        if sandbox.is_symlink():
            message = f"{sandbox} is a link, not the sandbox of a run; nothing was removed"
            raise WorkspaceError(message)
        remove_tree(sandbox, self._starter)

    def _forget(self, sandbox: Path, repo: str, run_id: RunId) -> None:
        """Remove the worktree record; a repository that is not there is left to Git.

        Git drops a record whose folder is gone after its own expiry time.
        """
        try:
            if not _repository_gone(Path(repo)):
                GitWorkspace(self._run_area, self._starter).forget(repo, run_id)
        except (WorkspaceError, WorkLogError, ProcessStartError, UnicodeError, OSError) as error:
            message = (
                f"{sandbox}: the folder is gone; the lock file and the worktree record in "
                f"{repo} are left for the next cleanup: {error}"
            )
            raise WorkspaceError(message) from error

    def remove_scratch(self, path: str) -> None:
        """Remove one scratch folder of the inspector; refuse anything else."""
        inside = Path(self._run_area, INSPECT_FOLDER)
        scratch = Path(path)
        ours = scratch.parent == inside and scratch.name.startswith(SCRATCH_PREFIX)
        if not ours or inside.is_symlink() or scratch.is_symlink():
            message = f"{path} is not a scratch folder of the inspector; nothing was removed"
            raise WorkspaceError(message)
        if scratch.exists():
            remove_tree(scratch, self._starter)
