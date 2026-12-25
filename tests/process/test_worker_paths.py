"""A worker can use the full paths of its own sandbox, and still sees nothing beside it.

Real `sandbox-exec` with the deny list of an account: the run area closed, and with the default
layout the store folder above it too.
"""

import json
import shutil
import unittest

from tests.process.test_seatbelt_confinement import ConfinementCase

LOOKS = """
import errno, json, os
def tried(act):
    try:
        act()
    except OSError as error:
        return errno.errorcode[error.errno]
    return "open"
area, store = {area!r}, {store!r}
mine = os.path.join(area, "neighbour")
found = {{
    "list the run area": tried(lambda: os.listdir(area)),
    "stat a neighbour": tried(lambda: os.stat(mine)),
    "list a neighbour": tried(lambda: os.listdir(mine)),
    "read a neighbour": tried(lambda: open(os.path.join(mine, "brief")).read()),
    "stat a name that is not there": tried(lambda: os.stat(os.path.join(area, "nobody"))),
    "create in the run area": tried(lambda: os.mkdir(os.path.join(area, "new"))),
}}
if {store_closed!r}:
    found["list the store"] = tried(lambda: os.listdir(store))
    found["stat a file of the store"] = tried(
        lambda: os.stat(os.path.join(store, "runs.sqlite3"))
    )
print(json.dumps(found))
"""


class AccountLayoutCase(ConfinementCase):
    """A sandbox below a closed run area, which is below the store folder."""

    def setUp(self) -> None:
        """Move the sandbox into store/runs, beside a neighbour run."""
        super().setUp()
        root = self.sandbox.parent
        self.store = root / "store"
        self.area = self.store / "runs"
        shutil.rmtree(self.sandbox)
        self.sandbox = self.area / self.run_id.sandbox_name
        self.worktree = self.sandbox / "worktree"
        self.worktree.mkdir(parents=True)
        (self.sandbox / "tmp").mkdir()
        (self.area / "neighbour").mkdir()
        (self.area / "neighbour" / "brief").write_text("theirs", encoding="utf-8")
        (self.store / "runs.sqlite3").write_text("rows", encoding="utf-8")

    def layouts(self) -> dict[str, tuple[str, ...]]:
        """Return the deny lists: the default one, and one with the run area elsewhere."""
        return {
            "the run area below the store": (str(self.store), str(self.area)),
            "a run area of its own": (str(self.area),),
        }


class OwnPathTests(AccountLayoutCase):
    """What a shell does with a full path works."""

    def assert_shell_works(self, script: str) -> None:
        """Run `script` in /bin/sh under every layout and expect it to succeed."""
        for name, denied in self.layouts().items():
            with self.subTest(layout=name):
                argv = ("/bin/sh", "-c", f"exec 2>&1; {script}")
                outcome = self.execute("", argv=argv, denied=denied)
                self.assertEqual(outcome.exit_status, 0, msg=outcome.stdout)

    def test_mkdir_with_parents_below_tmpdir(self) -> None:
        """`mkdir -p` asks about every folder on the way down."""
        self.assert_shell_works(f"mkdir -p '{self.sandbox}/tmp/a/b'")  # noqa: S108

    def test_mkdir_with_parents_below_the_worktree(self) -> None:
        """The same in the worktree."""
        self.assert_shell_works(f"mkdir -p '{self.worktree}/a/b'")

    def test_cd_by_a_full_path(self) -> None:
        """A shell walks the path before it changes into it."""
        (self.worktree / "a").mkdir()
        self.assert_shell_works(f"cd '{self.worktree}/a'")


class ClosedAroundTests(AccountLayoutCase):
    """The folders on the way give their own metadata and nothing else."""

    def test_nothing_beside_the_sandbox_is_opened(self) -> None:
        """No names, no neighbour, no file of the store."""
        for name, denied in self.layouts().items():
            with self.subTest(layout=name):
                code = LOOKS.format(
                    area=str(self.area), store=str(self.store), store_closed=len(denied) > 1
                )
                found = json.loads(self.execute(code, denied=denied).stdout)
                # The kernel says that a name is absent before it asks the profile, as before
                # this rule; a run's folder is named by a random id.
                self.assertEqual(found.pop("stat a name that is not there"), "ENOENT", msg="old")
                self.assertEqual(set(found.values()), {"EPERM"}, msg=str(found))


if __name__ == "__main__":
    unittest.main()
