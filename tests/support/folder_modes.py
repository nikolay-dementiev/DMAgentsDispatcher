"""Sets the mode of a folder in a test; the search bit of a folder is not an executable fake."""

import stat
from pathlib import Path


def set_folder_mode(folder: Path, mode: int) -> None:
    """Set the mode of `folder`; anything else is refused, so no fake can be made this way."""
    if not stat.S_ISDIR(folder.lstat().st_mode):
        message = f"not a folder: {folder}"
        raise NotADirectoryError(message)
    folder.chmod(mode)
