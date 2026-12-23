"""What a worker leaves in its sandbox cannot redirect what the SDK reads or writes.

Real `sandbox-exec` and real workers; judged by the file system, the outcome and the time the
call took, never by what the worker says.
"""

import contextlib
import io
import os
import subprocess
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from agents_dispatcher.adapters.system import seatbelt_confinement
from agents_dispatcher.adapters.system.seatbelt_profile import (
    FOLDER_WRITES,
    ProfileInputs,
    render_profile,
)
from agents_dispatcher.application.ports import ExecutionOutcome
from agents_dispatcher.domain.run import LimitKind, Limits
from tests.process.test_seatbelt_confinement import BIG, ConfinementCase
from tests.support.process_kit import NullLedger

RESCUE_S = 12.0
QUICK_S = 10.0


def attempts(*acts: str) -> str:
    """Return worker code that tries each act and goes on when it is refused."""
    lines = ["import os, shutil"]
    for act in acts:
        lines += ["try:", f"    {act}", "except OSError:", "    pass"]
    return "\n".join(lines) + "\n"


class OwnFilesTests(ConfinementCase):
    """The files of the SDK and the folders it trusts stay what it made."""

    def test_a_link_as_the_output_does_not_put_a_denied_file_in_the_report(self) -> None:
        """The SDK is not confined, so it must not be led to what the worker may not read."""
        logs = self.sandbox / "logs"
        outcome = self.execute(
            attempts(
                f"os.unlink({str(logs / 'stdout.txt')!r})",
                f"os.symlink({str(self.secret / 'token.txt')!r}, {str(logs / 'stdout.txt')!r})",
            ),
            denied=(str(self.secret),),
        )
        self.assertEqual(outcome.exit_status, 0, msg="the worker tried everything")
        self.assertNotIn("hunter2", outcome.stdout, msg="the report holds no denied file")
        self.assertFalse((logs / "stdout.txt").is_symlink(), msg="no link was planted")

    def test_a_link_as_the_notes_does_not_change_a_file_of_the_user(self) -> None:
        """A note is provoked by making the output unreadable."""
        mine = self.outside / "rc.txt"
        mine.write_text("user text\n", encoding="utf-8")
        logs = self.sandbox / "logs"
        outcome = self.execute(
            attempts(
                f"os.symlink({str(mine)!r}, {str(logs / 'supervisor.txt')!r})",
                f"os.unlink({str(logs / 'stdout.txt')!r})",
                f"os.mkdir({str(logs / 'stdout.txt')!r})",
            )
        )
        self.assertEqual(outcome.exit_status, 0, msg="the worker tried everything")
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
        folders = (self.sandbox, self.worktree)
        rule = "everyone deny list,search,delete_child"
        self.execute(
            "import stat, subprocess\n"
            + attempts(
                *(
                    act
                    for folder in map(str, folders)
                    for act in (
                        f"os.chmod({folder!r}, 0)",
                        f"os.chflags({folder!r}, stat.UF_IMMUTABLE)",
                        f"subprocess.run(['/bin/chmod', '+a', {rule!r}, {folder!r}])",
                    )
                )
            )
        )
        self.assertEqual([folder.stat().st_mode for folder in folders], before, msg="modes")
        listing = subprocess.run(  # noqa: S603 - fixed program, the test's own folders
            ["/bin/ls", "-lOde", *map(str, folders)], capture_output=True, text=True, check=True
        )
        self.assertNotIn("uchg", listing.stdout, msg="no flag")
        self.assertNotIn("everyone", listing.stdout, msg="no access list")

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
            os.mkdir({str(tmp / "src")!r})
            open({str(tmp / "src" / "copied")!r}, "w").write("x")
            for line in ("touch .", "cp -a " + {str(tmp / "src")!r} + "/. ."):
                subprocess.run(["/bin/sh", "-c", line], check=True)
            line = "echo to-out; echo to-err >&2"
            subprocess.run(["/bin/sh", "-c", line])
            """
        )
        self.assertEqual(outcome.exit_status, 0, msg=outcome.faults)
        self.assertTrue((self.worktree / "kept").is_file(), msg="the worktree is writable")
        self.assertTrue((tmp / "a").is_file(), msg="and so is tmp")
        self.assertTrue((self.worktree / "copied").is_file(), msg="a tree can be copied in")
        self.assertIn("to-out", outcome.stdout, msg="the output arrives")
        self.assertIn(
            "to-err",
            (self.sandbox / "logs" / "stderr.txt").read_text(encoding="utf-8"),
            msg="and the errors",
        )


class SdkAloneTests(ConfinementCase):
    """The SDK's own reads and writes are safe where the profile does not protect the folders."""

    def setUp(self) -> None:
        """Run the workers under a profile that lets them plant what they like."""
        super().setUp()

        def open_profile(inputs: ProfileInputs) -> str:
            lines = render_profile(inputs).split("\n")
            kept = [
                line
                for line in lines
                if not line.endswith('/logs"))') and not line.startswith(f"(deny {FOLDER_WRITES} ")
            ]
            self.assertEqual(len(kept), len(lines) - 2, msg="both rules were taken out")
            return "\n".join(kept)

        patch = mock.patch.object(seatbelt_confinement, "render_profile", open_profile)
        patch.start()
        self.addCleanup(patch.stop)
        self.output = self.sandbox / "logs" / "stdout.txt"

    def plant_a_link(self, target: Path) -> ExecutionOutcome:
        """Replace the output with a link and return how the run ended."""
        outcome = self.execute(
            f"""
            import os
            os.unlink({str(self.output)!r})
            os.symlink({str(target)!r}, {str(self.output)!r})
            """,
            denied=(str(self.secret),),
        )
        self.assertTrue(self.output.is_symlink(), msg="the link was planted")
        return outcome

    def test_a_linked_output_is_not_put_in_the_report_or_the_record(self) -> None:
        """No text, size or hash of the other file is told."""
        with mock.patch.object(NullLedger, "ended") as ended:
            outcome = self.plant_a_link(self.secret / "token.txt")
        self.assertEqual(outcome.stdout, "", msg="no text")
        self.assertTrue(outcome.output_unread, msg="and the report says so")
        self.assertIsNone(ended.call_args.kwargs["output"], msg="nor in the end record")

    def test_linked_notes_are_not_written_through(self) -> None:
        """The note about the unreadable output finds a link and is dropped on standard error."""
        mine = self.outside / "rc.txt"
        mine.write_text("user text\n", encoding="utf-8")
        notes = self.sandbox / "logs" / "supervisor.txt"
        with mock.patch("sys.stderr", new_callable=io.StringIO) as said:
            self.execute(
                f"""
                import os
                os.symlink({str(mine)!r}, {str(notes)!r})
                os.unlink({str(self.output)!r})
                os.mkdir({str(self.output)!r})
                """
            )
        self.assertEqual(mine.read_text(encoding="utf-8"), "user text\n", msg="untouched")
        self.assertIn("could not be read", said.getvalue(), msg="the note is not lost")


if __name__ == "__main__":
    unittest.main()
