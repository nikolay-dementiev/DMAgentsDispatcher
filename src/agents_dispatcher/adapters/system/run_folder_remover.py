"""Removes a run folder, its worktree record, its lock and the inspector's left-over scratch.

The folder and the record go through the one removal Git workspaces already use, so no link is
followed and nobody else's record is touched.
"""

from collections.abc import Callable
from pathlib import Path

from agents_dispatcher.adapters.system.git_workspace import GitWorkspace
from agents_dispatcher.adapters.system.run_owner_lock import FileRunOwners, OwnerLockError
from agents_dispatcher.adapters.system.storage_inventory import INSPECT_FOLDER, SCRATCH_PREFIX
from agents_dispatcher.adapters.system.tree_removal import remove_tree
from agents_dispatcher.application.errors import WorkspaceError
from agents_dispatcher.application.ports import ProcessStarter
from agents_dispatcher.domain.run import RunId


def _there(path: Path) -> bool:
    """Say whether something is at `path`; an error other than its absence is raised."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


class DiskFolderRemover:
    """A `FolderRemover` over the run area of one account."""

    def __init__(
        self,
        run_area: str,
        starter: ProcessStarter,
        repo_of: Callable[[RunId], str],
        owners: FileRunOwners,
    ) -> None:
        """Keep the run area, the starter of Git calls, the repositories and the owner locks."""
        self._run_area = run_area
        self._starter = starter
        self._repo_of = repo_of
        self._owners = owners

    def remove_folder(self, run_id: RunId) -> bool:
        """Remove the run's folder, record and lock; False while a process holds the run."""
        try:
            if self._owners.owner_alive(run_id):
                return False
            ownership = self._owners.hold(run_id)
        except OwnerLockError as error:
            raise WorkspaceError(str(error)) from error
        try:
            repo = self._repo_of(run_id)
            GitWorkspace(self._run_area, self._starter).forget(repo, run_id)
            if _there(Path(self._run_area, run_id.sandbox_name)):
                message = f"the repository {repo} is not there; the folder stays until it is back"
                raise WorkspaceError(message)
            self._owners.discard(run_id)
        except OwnerLockError as error:
            raise WorkspaceError(str(error)) from error
        finally:
            ownership.release()
        return True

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
