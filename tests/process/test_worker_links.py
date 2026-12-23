"""What a worker leaves in its sandbox cannot redirect what the SDK reads or writes.

Real `sandbox-exec` and real workers; judged by the file system, the outcome and the time the
call took, never by what the worker says.
"""

import contextlib
import os
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path

from agents_dispatcher.domain.run import LimitKind, Limits
from tests.process.test_seatbelt_confinement import BIG, ConfinementCase

RESCUE_S = 12.0
QUICK_S = 10.0


class OwnFilesTests(ConfinementCase):
    """The files of the SDK and the folders it trusts stay what it made."""

    def test_a_link_as_the_output_does_not_put_a_denied_file_in_the_report(self) -> None:
        """The SDK is not confined, so it must not be led to what the worker may not read."""
        logs = self.sandbox / "logs"
        outcome = self.execute(
            f"""
            import os
            os.unlink({str(logs / "stdout.txt")!r})
            os.symlink({str(self.secret / "token.txt")!r}, {str(logs / "stdout.txt")!r})
            """,
            denied=(str(self.secret),),
        )
        self.assertNotIn("hunter2", outcome.stdout, msg="the report holds no denied file")
        self.assertFalse((logs / "stdout.txt").is_symlink(), msg="no link was planted")

    def test_a_link_as_the_notes_does_not_change_a_file_of_the_user(self) -> None:
        """A note is provoked by making the output unreadable."""
        mine = self.outside / "rc.txt"
        mine.write_text("user text\n", encoding="utf-8")
        logs = self.sandbox / "logs"
        self.execute(
            f"""
            import os
            os.symlink({str(mine)!r}, {str(logs / "supervisor.txt")!r})
            os.unlink({str(logs / "stdout.txt")!r})
            os.mkdir({str(logs / "stdout.txt")!r})
            """
        )
        self.assertEqual(mine.read_text(encoding="utf-8"), "user text\n", msg="untouched")

    def rescue(self, pipe: Path) -> None:
        """Release a reader that is blocked on `pipe`, so that a failure does not hang."""

        def release() -> None:
            # The pipe goes first, so a reader that looks again finds nothing to block on.
            if pipe.is_fifo():
                moved = pipe.with_name("released")
                pipe.rename(moved)
                with contextlib.suppress(OSError):  # no reader is waiting: nothing to release
                    os.close(os.open(moved, os.O_WRONLY | os.O_NONBLOCK))

        timer = threading.Timer(RESCUE_S, release)
        timer.start()
        self.addCleanup(timer.cancel)

    def run_with_a_pipe_as_the_output(
        self, rest: str, *, limits: Limits, sink: Callable[[str], None] | None
    ) -> tuple[LimitKind | None, float]:
        """Return the limit that ended the run and how long the call took."""
        pipe = self.sandbox / "logs" / "stdout.txt"
        self.rescue(pipe)
        began = time.monotonic()
        path = repr(str(pipe))
        plant = f"try:\n    os.unlink({path}); os.mkfifo({path})\nexcept OSError:\n    pass"
        code = f"import os, time\n{plant}\n{rest}"  # the worker goes on whatever was refused
        outcome = self.execute(code, limits=limits, sink=sink)
        return outcome.limit_hit, time.monotonic() - began

    def test_a_pipe_as_the_output_does_not_stop_the_watch(self) -> None:
        """The time limit is still applied while the output is followed."""
        limit, took = self.run_with_a_pipe_as_the_output(
            "time.sleep(30)",
            limits=Limits(hard_s=3.0, memory_bytes=BIG.memory_bytes),
            sink=lambda _text: None,
        )
        self.assertLess(took, QUICK_S, msg="the watch was not blocked")
        self.assertIs(limit, LimitKind.TIME, msg="and the limit was applied")

    def test_a_pipe_as_the_output_does_not_hold_the_end_of_the_run(self) -> None:
        """The worker ends; so does the run."""
        _limit, took = self.run_with_a_pipe_as_the_output("", limits=BIG, sink=None)
        self.assertLess(took, QUICK_S, msg="nothing waited for a writer")

    def test_the_folders_the_sdk_trusts_cannot_be_replaced(self) -> None:
        """The logs, the sandbox and the worktree stay folders, and the logs take no new file."""
        logs = self.sandbox / "logs"
        self.execute(
            f"""
            import os, shutil
            os.chdir("/")
            def attempt(act, *args):
                try:
                    act(*args)
                except OSError:
                    pass
            attempt(open, {str(logs / "added.txt")!r}, "w")
            attempt(os.rename, {str(logs)!r}, {str(self.sandbox / "moved")!r})
            for folder in ({str(self.worktree)!r}, {str(self.sandbox)!r}):
                shutil.rmtree(folder, ignore_errors=True)
                attempt(os.rename, folder, folder + ".moved")
                attempt(os.symlink, {str(self.outside)!r}, folder)
            """
        )
        for folder in (self.sandbox, self.worktree, logs):
            self.assertTrue(folder.is_dir() and not folder.is_symlink(), msg=str(folder))
        self.assertFalse((logs / "added.txt").exists(), msg="nothing was written by path")

    def test_the_flags_and_modes_of_the_trusted_folders_cannot_be_changed(self) -> None:
        """A folder that cannot be listed or removed would hold the run's cleanup."""
        before = [folder.stat().st_mode for folder in (self.sandbox, self.worktree)]
        for folder, mode in zip((self.sandbox, self.worktree), before, strict=True):
            self.addCleanup(folder.chmod, mode)  # or a failure leaves a folder nobody can remove
        self.execute(
            f"""
            import os
            for folder in ({str(self.sandbox)!r}, {str(self.worktree)!r}):
                try:
                    os.chmod(folder, 0)
                except OSError:
                    pass
            """
        )
        after = [folder.stat().st_mode for folder in (self.sandbox, self.worktree)]
        self.assertEqual(after, before, msg="modes")

    def test_normal_work_below_the_folders_goes_on(self) -> None:
        """Files in the worktree and in the scratch folder, and the standard streams."""
        tmp = self.sandbox / "tmp"
        tmp.mkdir()
        outcome = self.execute(
            f"""
            import os, shutil, subprocess
            os.mkdir("d")
            open("d/new", "w").write("x")
            os.rename("d/new", "kept")
            shutil.rmtree("d")
            open({str(tmp / "a")!r}, "w").write("x")
            line = "echo to-out; echo to-err >&2"
            subprocess.run(["/bin/sh", "-c", line])
            """
        )
        self.assertEqual(outcome.exit_status, 0, msg=outcome.faults)
        self.assertTrue((self.worktree / "kept").is_file(), msg="the worktree is writable")
        self.assertTrue((tmp / "a").is_file(), msg="and so is tmp")
        self.assertIn("to-out", outcome.stdout, msg="the output arrives")
        self.assertIn(
            "to-err",
            (self.sandbox / "logs" / "stderr.txt").read_text(encoding="utf-8"),
            msg="and the errors",
        )


if __name__ == "__main__":
    unittest.main()
