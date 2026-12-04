"""The work-log records of a process the SDK starts: before it starts, once it runs, when it ends.

The start record is never held in the outbox: a process starts only after its record is on disk.
An argument is cut at a bound, and the profile text of a sandbox command is replaced by its size
and hash, so one argument can neither fill the log nor leak a long policy text.
"""

import hashlib
import re
from collections.abc import Sequence

from agents_dispatcher.adapters.system.log_excerpt import (
    REDACTED,
    compile_patterns,
    result_of_output,
)
from agents_dispatcher.adapters.system.log_record import (
    RecordExec,
    RecordKind,
    RecordLevel,
    RecordResult,
)
from agents_dispatcher.adapters.system.work_log import WorkLog
from agents_dispatcher.application.ports import OutputDigest, ProcessSpec

PROFILE_FLAG = "-p"
PROFILE_INDEX = 2  # `sandbox-exec -p <profile>`: the profile is the third element
_SECRET_FLAG = re.compile(
    r"^--?[a-z0-9_-]*(password|passwd|secret|token|api[-_]?key)[a-z0-9_-]*$", re.IGNORECASE
)
PS_ARGV = ("/bin/ps", "-ax", "-o", "pid=,pgid=")
SANDBOX_COMMAND = "sandbox-exec"


class WorkLogProcessLedger:
    """Implements `ProcessLedger` over the work log."""

    def __init__(
        self,
        work_log: WorkLog,
        *,
        argv_element_bytes: int,
        excerpt_bytes: int,
        redaction_patterns: Sequence[str],
    ) -> None:
        """Keep the log, the two bounds and the compiled redaction patterns."""
        self._log = work_log
        self._argv_element_bytes = argv_element_bytes
        self._excerpt_bytes = excerpt_bytes
        self._patterns = compile_patterns(redaction_patterns)

    def starting(self, spec: ProcessSpec, process_id: str, env_names: Sequence[str]) -> None:
        """Write the start record to disk; it is never held, so a failure stops the start."""
        self._log.write(
            RecordKind.PROCESS_START,
            RecordLevel.INFO,
            spec.component,
            "process.start",
            run_id=spec.run_id,
            exec_part=RecordExec(self._argv(spec.argv), spec.cwd, tuple(env_names)),
            data={"process_id": process_id},
            hold=False,
        )

    def started(
        self, spec: ProcessSpec, process_id: str, pid: int, start_time_s: float | None
    ) -> None:
        """Write the identity of the child: the pid and the start time a cleanup can match."""
        self._log.write(
            RecordKind.PROCESS_START,
            RecordLevel.INFO,
            spec.component,
            "process.started",
            run_id=spec.run_id,
            data={"process_id": process_id, "pid": pid, "process_start": start_time_s},
            hold=False,  # a held record is invisible to the cleanup that needs this identity
        )

    def table_look(
        self,
        spec: ProcessSpec,
        process_id: str,
        *,
        ps_pid: int,
        returncode: int,
        duration_s: float,
    ) -> None:
        """Write one record for a run of `ps`, which its parent reported after the fact."""
        self._log.write(
            RecordKind.PROCESS_END,
            RecordLevel.INFO,
            spec.component,
            "process.shim_ps",
            run_id=spec.run_id,
            exec_part=RecordExec(PS_ARGV, None, ()),
            result=RecordResult(returncode, None, duration_s, None, None, None),
            data={"process_id": process_id, "pid": ps_pid, "reported_after_the_fact": True},
        )

    def ended(  # noqa: PLR0913 - one value per member of the result the format names
        self,
        spec: ProcessSpec,
        process_id: str,
        *,
        returncode: int | None,
        signal: int | None,
        duration_s: float,
        output: OutputDigest | None,
    ) -> None:
        """Write how the process ended, with the output by size and hash and a bounded excerpt."""
        self._log.write(
            RecordKind.PROCESS_END,
            RecordLevel.INFO,
            spec.component,
            "process.end",
            run_id=spec.run_id,
            result=result_of_output(
                exit_code=returncode,
                signal=signal,
                duration_s=duration_s,
                output=output,
                excerpt_bytes=self._excerpt_bytes,
                patterns=self._patterns,
            ),
            data={"process_id": process_id},
        )

    def _argv(self, argv: Sequence[str]) -> tuple[str, ...]:
        """Return the argument vector with the sandbox profile replaced and long items cut."""
        sandboxed = bool(argv) and argv[0].rsplit("/", 1)[-1] == SANDBOX_COMMAND
        shown: list[str] = []
        for index, item in enumerate(argv):
            if sandboxed and index == PROFILE_INDEX and argv[index - 1] == PROFILE_FLAG:
                shown.append(self._profile_placeholder(item))
            elif index > 0 and _SECRET_FLAG.match(argv[index - 1]):
                shown.append(REDACTED)  # the flag names a secret and the value follows it apart
            else:
                shown.append(self._cut(item))
        return tuple(shown)

    def _cut(self, item: str) -> str:
        """Redact one argument, then cut it at the bound and note its size.

        The redaction comes first so that a cut can never leave the front of a secret in clear.
        """
        for pattern in self._patterns:
            item = pattern.sub(REDACTED, item)
        encoded = item.encode("utf-8")
        if len(encoded) <= self._argv_element_bytes:
            return item
        kept = encoded[: self._argv_element_bytes].decode("utf-8", errors="ignore")
        return f"{kept}...[{len(encoded)} bytes]"

    @staticmethod
    def _profile_placeholder(profile: str) -> str:
        """Replace a sandbox profile by its size and SHA-256."""
        raw = profile.encode("utf-8")
        return f"<sandbox profile {len(raw)} bytes sha256 {hashlib.sha256(raw).hexdigest()}>"
