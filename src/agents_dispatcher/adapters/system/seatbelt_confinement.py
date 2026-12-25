"""Runs a worker inside a Seatbelt profile, watches it, stops it and sweeps after it.

Process shape (PLAN-4 section 2): the supervisor starts the launcher shim in its own session.
The shim leads the worker's process group and ends it when the control pipe closes, so a
supervisor that dies cannot leave a worker behind. Time and memory are watched here, over the
whole tree of processes that belong to the run (O1 layer 3). After the group is gone, the
cleanup rounds find what is left by group, ancestry, marker and folder, stop it and report it.
"""

import contextlib
import json
import os
import stat
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Protocol

from agents_dispatcher.adapters.system import launcher_shim
from agents_dispatcher.adapters.system.disk_watch import DiskReading, DiskWatch
from agents_dispatcher.adapters.system.log_excerpt import digest_of, digest_stream
from agents_dispatcher.adapters.system.output_tail import OutputTail
from agents_dispatcher.adapters.system.protection import never_signalled
from agents_dispatcher.adapters.system.run_folders import run_folders
from agents_dispatcher.adapters.system.sandbox_files import open_in_sandbox
from agents_dispatcher.adapters.system.seatbelt_profile import (
    ProfileInputs,
    ProviderProfile,
    render_profile,
)
from agents_dispatcher.application.cleanup_notes import told
from agents_dispatcher.application.containment import (
    CleanupResult,
    CleanupVerdict,
    ContainmentCleanup,
    RunObserver,
)
from agents_dispatcher.application.errors import LaunchError, ProcessStartError, WorkLogError
from agents_dispatcher.application.ports import (
    AwakeClock,
    CleanupObserver,
    Clock,
    DiskWalk,
    EgressEndpoint,
    ExecutionOutcome,
    LineStream,
    OutputDigest,
    PipedProcess,
    PreparedWorkspace,
    ProcessCensus,
    ProcessIdentity,
    ProcessLedger,
    ProcessSpec,
    ProcessStarter,
    Signaller,
    Sleeper,
    WorkerCommand,
)
from agents_dispatcher.application.settings import ObservationSettings, WalkSettings
from agents_dispatcher.domain.attribution import PROCESS_ID_ENV, RunFacts
from agents_dispatcher.domain.process import Absence, ProcessBasics, ProcessKey
from agents_dispatcher.domain.routing import TaskMode
from agents_dispatcher.domain.run import LimitKind, Limits

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
MARKER_ENV = "AGENTSD_RUN_ID"
PRIVATE_MODE = 0o700
PRIVATE_FILE_MODE = 0o600
SHIM_EXIT_MARGIN_S = 2.0
LAUNCHER_LOST = "the launcher of the worker ended without reporting how the worker ended"
WATCH_FAILED = "the watch of the worker failed"
CAPTURED_LOGS = ("stdout.txt", "stderr.txt")
TAIL_CHUNK_BYTES = 1_048_576  # one look at the output of the worker reads at most this much
STARTED_PREFIX = "STARTED "
PS_PREFIX = "PS "
PS_FIELDS = 3
EXIT_PREFIX = "EXIT "
FAILED_PREFIX = "LAUNCH_FAILED "


class ProcessTable(Protocol):
    """The reads of the process table the confinement needs."""

    def group_members(self, pgid: int) -> list[int]:
        """Return the pids of a process group."""
        ...

    def basics(self, pid: int) -> ProcessBasics | Absence:
        """Return parent, group, start time and descriptors, or why they are unreadable."""
        ...

    def footprint(self, pid: int) -> int | None:
        """Return the physical footprint in bytes, or None when gone."""
        ...

    def environment(self, pid: int) -> dict[str, str] | None:
        """Return the environment at exec, or None when unreadable."""
        ...


@dataclass(frozen=True)
class ConfinementConfig:
    """Settings the confinement consumes; every value comes from the settings file."""

    denied_reads: tuple[str, ...]
    term_grace_s: float
    kill_wait_s: float
    scan_s: float
    interpreter: str
    provider: ProviderProfile
    observation: ObservationSettings
    file_bytes: int
    descriptors: int
    aggregate_descriptors: int
    output_bytes: int
    sandbox_bytes: int
    sandbox_inodes: int
    walk: WalkSettings


@dataclass
class _Worker:
    """The worker as the log knows it: its spec and id, and when it was seen to start."""

    spec: ProcessSpec
    process_id: str
    started_at: float | None = None


@dataclass(frozen=True)
class _Launched:
    """The shim and the control pipe that holds it, with the records of both processes."""

    shim: PipedProcess
    shim_spec: ProcessSpec
    control: int
    worker: _Worker


@dataclass(frozen=True)
class _Meters:
    """What the watch reads on every scan."""

    observer: RunObserver
    disk: DiskWatch
    logs: Path
    tail: OutputTail


@dataclass(frozen=True)
class _WatchEnd:
    """How the watch ended: the worker's status, a measured breach, a lost view or a stop."""

    exit_status: int | None = None
    limit_hit: LimitKind | None = None
    stopped: bool = False
    observation_lost: str | None = None
    log_unavailable: str | None = None


@dataclass
class _Watched:
    """What the watch and the steps that ended it brought."""

    end: _WatchEnd
    faults: list[str]
    unstarted: LaunchError | None = None  # the launcher refused, or vanished
    gone: bool = False  # the launcher vanished: the worker ends only in the sweep


def _broken(error: Exception) -> _WatchEnd:
    """Return the end of a watch that `error` broke: nothing is known about the worker's end."""
    if isinstance(error, WorkLogError):
        return _WatchEnd(log_unavailable=str(error))
    return _WatchEnd(observation_lost=f"{WATCH_FAILED}: {told(error)}")


def _output_size(logs: Path) -> int:
    """Return the bytes the worker has written to its captured streams so far, both together."""
    total = 0
    for name in CAPTURED_LOGS:
        try:
            status = (logs / name).lstat()
        except FileNotFoundError:
            continue  # not created yet: nothing written
        if stat.S_ISREG(status.st_mode):  # a link has no size of the worker's own
            total += status.st_size
    return total


class SeatbeltConfinement:
    """A `Confinement` over `sandbox-exec`, the launcher shim and the process table."""

    def __init__(  # noqa: PLR0913 - the composition root wires exactly these collaborators
        self,
        config: ConfinementConfig,
        *,
        table: ProcessTable,
        clock: Clock,
        awake: AwakeClock,
        census: ProcessCensus,
        signaller: Signaller,
        sleeper: Sleeper,
        disk_walk: DiskWalk,
        protected: Callable[[str], frozenset[ProcessKey]],
        starter: ProcessStarter,
        ledger: ProcessLedger,
        new_process_id: Callable[[], str],
        observer: CleanupObserver,
    ) -> None:
        """Keep the settings and the collaborators.

        `protected` returns, for a run marker, the identities of the other live runs' processes
        (supervisor and shim leader): they are never attributed, whatever they hold open.
        """
        self._config = config
        self._table = table
        self._clock = clock  # counts a sleep of the machine: the hard limit, the durations
        self._awake = awake  # does not: the age of a look, the intervals of the watch
        self._census = census
        self._signaller = signaller
        self._sleeper = sleeper
        self._disk_walk = disk_walk
        self._protected = protected
        self._observer = observer
        self._starter = starter
        self._ledger = ledger
        self._new_process_id = new_process_id

    def run(  # noqa: PLR0913, PLR0917 - the port signature
        self,
        command: WorkerCommand,
        workspace: PreparedWorkspace,
        egress: EgressEndpoint,
        limits: Limits,
        on_started: Callable[[ProcessIdentity], None],
        should_stop: Callable[[], bool],
        mode: TaskMode,
    ) -> ExecutionOutcome:
        """Run, watch, stop and sweep.

        Once the launcher has the specification, a fault is told in the outcome. `LaunchError` is
        raised only when the run is shown to have started nothing.
        """
        marker = workspace.run_id.value
        self._require_executable(command)
        before_start = time.time()
        try:
            logs = self._prepare_logs(workspace, command)
            launched = self._start_shim(command, workspace, egress, logs, marker, mode)
        except (OSError, ValueError) as error:  # before the launcher has the specification
            message = f"the launch could not be prepared: {error!r}"
            raise LaunchError(message) from error
        shim = launched.shim
        try:
            facts = self._facts(shim.pid, before_start, marker, workspace)
        except Exception as error:  # noqa: BLE001 - told in the outcome
            return self._give_up(launched, logs, error)
        except BaseException:
            self._stop(launched, logs)
            raise
        observer = RunObserver(self._census, self._awake, self._config.observation, facts)
        disk = DiskWatch(self._disk_walk, self._awake, self._config.walk, facts.roots)
        tail = OutputTail(logs / "stdout.txt", command.output_sink, chunk_bytes=TAIL_CHUNK_BYTES)
        meters = _Meters(observer, disk, logs, tail)
        try:
            watched = self._attend(launched, limits, meters, on_started, should_stop)
        except BaseException:
            self._sweep_after_failure(facts, observer, logs)
            raise
        faults = watched.faults
        result: CleanupResult | None = None
        try:
            result = self._sweep(facts, observer, logs)
        except Exception as error:  # noqa: BLE001 - told in the outcome
            faults.append(f"the cleanup of the run did not finish: {told(error)}")
            _note(logs, f"{faults[-1]}\n")
        finally:
            if watched.gone:  # nothing else ends the worker, so it has ended only now
                record = partial(self._record_the_end, launched.worker, meters, watched.end)
                faults += self._run_each([record], logs)
        nobody = (
            result is not None
            and result.verdict is CleanupVerdict.OBSERVED_EMPTY
            and not result.killed
        )
        # No report of a start and the run shown empty: nothing was started.
        if watched.unstarted is not None and nobody and launched.worker.started_at is None:
            if not faults:
                raise watched.unstarted
            # The sandbox of a run that started nothing is removed, and the notes in it with it.
            message = "; ".join((str(watched.unstarted), *faults))
            raise LaunchError(message) from watched.unstarted
        return self._outcome(logs, watched.end, result, faults)

    def _give_up(self, launched: _Launched, logs: Path, error: Exception) -> ExecutionOutcome:
        """End a run whose facts could not be read: the group is ended, nothing is swept."""
        faults = self._run_each(
            [
                lambda: self._stop(launched, logs),
                lambda: self._worker_ended(launched.worker, _WatchEnd(), logs),
            ],
            logs,
        )
        first = f"the facts of the run could not be read: {told(error)}"
        _note(logs, f"{first}\n")
        return self._outcome(logs, _broken(error), None, [first, *faults])

    def _attend(
        self,
        launched: _Launched,
        limits: Limits,
        meters: _Meters,
        on_started: Callable[[ProcessIdentity], None],
        should_stop: Callable[[], bool],
    ) -> _Watched:
        """Watch the worker to its end and close the launcher; a fault is kept, not raised."""
        logs = meters.logs
        watched = _Watched(_WatchEnd(), [])
        try:
            meters.disk.start()
            on_started(self._shim_identity(launched.shim.pid, logs))
            watched.end = self._watch(launched.shim, limits, meters, should_stop, launched.worker)
        except _LauncherGoneError as error:
            watched.unstarted, watched.gone = error, True  # judged by what the sweep finds
            watched.end = _WatchEnd(observation_lost=LAUNCHER_LOST)
            _note(logs, f"{LAUNCHER_LOST}\n")
        except LaunchError as error:
            watched.unstarted = error
            lost = f"the worker could not be launched: {error}"
            watched.end = _WatchEnd(observation_lost=lost)
        except Exception as error:  # noqa: BLE001 - told in the outcome
            watched.faults.append(f"{WATCH_FAILED}: {told(error)}")
            _note(logs, f"{watched.faults[-1]}\n")
            watched.end = _broken(error)
        finally:
            steps = [meters.disk.stop, lambda: self._stop(launched, logs)]
            if not watched.gone:
                steps.append(lambda: self._record_the_end(launched.worker, meters, watched.end))
            watched.faults += self._run_each(steps, logs)
        return watched

    def _record_the_end(self, worker: _Worker, meters: _Meters, end: _WatchEnd) -> None:
        """Hand over the rest of the output, then write how the worker ended."""
        self._follow(meters.tail, meters.logs, everything=True)
        self._worker_ended(worker, end, meters.logs)

    @staticmethod
    def _outcome(
        logs: Path, end: _WatchEnd, result: CleanupResult | None, faults: list[str]
    ) -> ExecutionOutcome:
        """Put together what the watch saw, what the sweep found and what failed on the way.

        `result` is None when no sweep was made: then nothing is shown empty.
        """
        survivors: tuple[str, ...] = ()
        if result is not None:
            pids = {key.pid for key in result.killed} | {s.key.pid for s in result.survivors}
            survivors = tuple(f"pid {pid}" for pid in sorted(pids))
        unread = False
        stdout = ""
        try:
            descriptor = open_in_sandbox(logs / "stdout.txt", os.O_RDONLY)
            with os.fdopen(descriptor, encoding="utf-8", errors="replace") as handle:
                stdout = handle.read()
        except OSError as error:
            unread = True
            faults = [*faults, f"the output of the worker could not be read: {error}"]
            _note(logs, f"{faults[-1]}\n")
        return ExecutionOutcome(
            exit_status=end.exit_status,
            stdout=stdout,
            survivors=survivors,
            unresolved=() if result is None else result.unresolved(),
            limit_hit=end.limit_hit,
            stopped=end.stopped,
            observation_lost=end.observation_lost,
            cleanup_uncertain=(
                result is None or result.verdict is CleanupVerdict.CLEANUP_UNCERTAIN
            ),
            unreadable=(
                () if result is None else tuple(f"pid {key.pid}" for key in result.unreadable)
            ),
            faults=tuple(faults),
            log_unavailable=end.log_unavailable,
            output_unread=unread,
        )

    @staticmethod
    def _run_each(steps: list[Callable[[], None]], logs: Path) -> list[str]:
        """Run every step that ends the watch; return what failed, noted as it happened."""
        faults: list[str] = []
        for step in steps:
            try:
                step()
            except Exception as error:  # noqa: BLE001 - told in the outcome, and noted
                faults.append(f"a step of ending the run failed: {told(error)}")
                _note(logs, f"{faults[-1]}\n")
        return faults

    def _sweep(self, facts: RunFacts, observer: RunObserver, logs: Path) -> CleanupResult:
        """End every process of the run that is still there and note what could not be recorded."""
        cleanup = ContainmentCleanup(
            self._census, self._signaller, self._sleeper, self._config.observation, self._observer
        )
        result = cleanup.run(replace(facts, remembered=observer.remembered))
        self._note_cleanup_faults(logs, result.log_faults)
        return result

    def _sweep_after_failure(self, facts: RunFacts, observer: RunObserver, logs: Path) -> None:
        """Sweep a run that is ending with an error; nothing here may replace that error."""
        try:
            result = self._sweep(facts, observer, logs)
        except Exception as error:  # noqa: BLE001 - the first error reaches the caller
            _note(logs, f"the cleanup of a failed run did not finish: {error!r}\n")
            return
        if result.unresolved():
            left = ", ".join(f"pid {item.pid}" for item in result.unresolved())
            _note(logs, f"the cleanup of a failed run left processes unresolved: {left}\n")
        elif result.verdict is CleanupVerdict.CLEANUP_UNCERTAIN:
            _note(logs, "the process table of a failed run could not be shown empty\n")

    def _shim_identity(self, shim_pid: int, logs: Path) -> ProcessIdentity:
        """Name the shim's group and start time; an unreadable start time is None and noted."""
        reading = self._table.basics(shim_pid)
        if isinstance(reading, ProcessBasics):
            return ProcessIdentity(shim_pid, reading.start_time)
        note = (
            f"the start time of the worker shim {shim_pid} could not be read ({reading.name}); "
            "its row will not identify a live group\n"
        )
        _note(logs, note)
        return ProcessIdentity(shim_pid, None)

    @staticmethod
    def _require_executable(command: WorkerCommand) -> None:
        """Refuse a worker that cannot be executed: sandbox-exec would only report a status."""
        executable = Path(command.argv[0]) if command.argv else None
        if executable is None or not executable.is_file() or not os.access(executable, os.X_OK):
            message = f"worker executable {command.argv[:1]} is missing or not executable"
            raise LaunchError(message)

    @staticmethod
    def _prepare_logs(workspace: PreparedWorkspace, command: WorkerCommand) -> Path:
        """Create the private log folder and write the brief that becomes standard input."""
        logs = Path(workspace.sandbox_dir).resolve() / "logs"
        logs.mkdir(mode=PRIVATE_MODE, exist_ok=True)
        brief = logs / "brief.txt"
        brief.touch(mode=PRIVATE_FILE_MODE)
        brief.write_text(command.stdin, encoding="utf-8")
        return logs

    def _start_shim(  # noqa: PLR0913, PLR0917 - every input is a distinct fact of the run
        self,
        command: WorkerCommand,
        workspace: PreparedWorkspace,
        egress: EgressEndpoint,
        logs: Path,
        marker: str,
        mode: TaskMode,
    ) -> _Launched:
        """Record the worker, then start the shim in its own session and hand it the spec."""
        sandbox = str(Path(workspace.sandbox_dir).resolve())
        denied = tuple(str(Path(path).resolve()) for path in self._config.denied_reads)
        profile = render_profile(
            ProfileInputs(
                sandbox,
                egress.port,
                denied,
                mode,
                str(Path(workspace.worktree_dir).resolve()),
                self._config.provider,
            )
        )
        worker = self._record_worker_start(command, profile, marker)
        spec = {
            "argv": list(worker.spec.argv),
            "env": dict(worker.spec.environment or {}),
            "cwd": command.cwd,
            "stdin_path": str(logs / "brief.txt"),
            "stdout_path": str(logs / "stdout.txt"),
            "stderr_path": str(logs / "stderr.txt"),
            "term_grace_s": self._config.term_grace_s,
            "file_bytes": self._config.file_bytes,
            "descriptors": self._config.descriptors,
        }
        read_end, write_end = os.pipe()
        shim_spec = ProcessSpec(
            component="confinement",
            argv=(
                self._config.interpreter,
                "-I",
                "-S",
                "-B",
                launcher_shim.__file__,
                str(read_end),
            ),
            run_id=marker,
            pass_fds=(read_end,),
        )
        try:
            shim = self._starter.start_piped(shim_spec)
        except ProcessStartError as error:
            os.close(write_end)
            message = f"cannot start the launcher shim: {error}"
            raise LaunchError(message) from error
        except BaseException:
            os.close(write_end)
            raise
        finally:
            os.close(read_end)
        launched = _Launched(shim, shim_spec, write_end, worker)
        try:
            shim.send(json.dumps(spec))
        except (ProcessStartError, LaunchError, OSError) as error:
            faults = self._run_each([lambda: self._stop(launched, logs)], logs)
            message = f"cannot hand the specification to the launcher shim: {error}"
            message = "; ".join((message, *faults))
            raise LaunchError(message) from error
        return launched

    def _record_worker_start(self, command: WorkerCommand, profile: str, marker: str) -> _Worker:
        """Write the worker's start record; raises `WorkLogError` and then nothing is started."""
        process_id = self._new_process_id()
        environment = {
            **command.environment,
            MARKER_ENV: marker,
            PROCESS_ID_ENV: process_id,
        }
        spec = ProcessSpec(
            component="worker",
            argv=(SANDBOX_EXEC, "-p", profile, *command.argv),
            cwd=command.cwd,
            environment=environment,
            run_id=marker,
        )
        self._ledger.starting(spec, process_id, sorted(environment))
        return _Worker(spec, process_id)

    def _note_log_fault(self, logs: Path, error: WorkLogError) -> None:
        """Say in the run's supervisor notes that a process record could not be written."""
        _note(logs, f"a process record could not be written: {error}\n")

    @staticmethod
    def _note_cleanup_faults(logs: Path, faults: tuple[str, ...]) -> None:
        """Say in the run's supervisor notes which records of the cleanup were not written."""
        if not faults:
            return
        _note(
            logs, "".join(f"a cleanup record could not be written: {fault}\n" for fault in faults)
        )

    def _follow(self, tail: OutputTail, logs: Path, *, everything: bool) -> None:
        """Hand the new output of the worker to its sink; a log fault is noted, never raised."""
        try:
            if everything:
                tail.drain()
            else:
                tail.pump()
        except (WorkLogError, OSError) as error:
            _note(logs, f"a tool call record could not be written: {error}\n")

    def _worker_started(self, worker: _Worker, pid: int, logs: Path) -> None:
        """Write the worker's pid and start time once the shim has reported its pid."""
        reading = self._table.basics(pid)
        start = reading.start_time if isinstance(reading, ProcessBasics) else None
        worker.started_at = self._clock.now()
        try:
            self._ledger.started(worker.spec, worker.process_id, pid, start)
        except WorkLogError as error:
            self._note_log_fault(logs, error)

    def _worker_ended(self, worker: _Worker, end: _WatchEnd, logs: Path) -> None:
        """Write how the worker ended; no status is known when it was stopped from outside."""
        status = end.exit_status
        signal_number = -status if status is not None and status < 0 else None
        started = worker.started_at
        output: OutputDigest | None
        try:
            descriptor = open_in_sandbox(logs / "stdout.txt", os.O_RDONLY)
            with os.fdopen(descriptor, "rb") as handle:
                output = digest_stream(handle, TAIL_CHUNK_BYTES)
        except FileNotFoundError:
            output = digest_of(b"")  # the worker never wrote: an empty output is the truth
        except OSError as error:
            output = None  # no size or hash is claimed for an output that could not be read
            _note(logs, f"the output of the worker could not be read for its end record: {error}\n")
        try:
            self._ledger.ended(
                worker.spec,
                worker.process_id,
                returncode=None if status is None or status < 0 else status,
                signal=signal_number,
                duration_s=0.0 if started is None else self._clock.now() - started,
                output=output,
            )
        except WorkLogError as error:
            self._note_log_fault(logs, error)

    def _watch(
        self,
        shim: PipedProcess,
        limits: Limits,
        meters: "_Meters",
        should_stop: Callable[[], bool],
        worker: _Worker,
    ) -> "_WatchEnd":
        """Wait for the worker to end, a limit to trip or the run to become unobservable."""
        started = self._clock.now()
        stream = shim.stdout
        while True:
            wait_s = min(self._config.scan_s, meters.observer.next_look_in())
            reported = self._read_reports(stream, worker, meters.logs, wait_s)
            if reported is not None:
                return reported
            self._follow(meters.tail, meters.logs, everything=False)
            breach = self._breach(started, limits, meters)
            if breach is not None:
                return breach
            if should_stop():
                return _WatchEnd(stopped=True)

    def _read_reports(
        self, stream: LineStream, worker: _Worker, logs: Path, wait_s: float
    ) -> "_WatchEnd | None":
        """Read what the shim reports within `wait_s`; return the worker's end when it is there.

        Every report that is already waiting is read before the caller judges a limit or a stop:
        a worker that has ended is not stopped, and not told as timed out.
        """
        line = stream.read_line(wait_s)
        while line is not None:
            text = line.strip()
            if not text:
                message = "the launcher shim ended without reporting"
                raise _LauncherGoneError(message)
            if text.startswith(FAILED_PREFIX):
                raise LaunchError(text.removeprefix(FAILED_PREFIX))
            if text.startswith(STARTED_PREFIX):
                self._worker_started(worker, int(text.removeprefix(STARTED_PREFIX)), logs)
            if text.startswith(EXIT_PREFIX):
                return _WatchEnd(exit_status=int(text.removeprefix(EXIT_PREFIX)))
            line = stream.read_line(0.0)
        return None

    def _breach(self, started: float, limits: Limits, meters: "_Meters") -> "_WatchEnd | None":
        """Return how the run must end now because of a limit or a lost view, or None."""
        disk = meters.disk.reading()
        limit = self._limit_hit(started, limits, meters, disk)
        if limit is not None:
            return _WatchEnd(limit_hit=limit)
        lost = meters.observer.lost() or disk.lost
        return None if lost is None else _WatchEnd(observation_lost=lost)

    def _limit_hit(
        self, started: float, limits: Limits, meters: "_Meters", disk: DiskReading
    ) -> LimitKind | None:
        """Return the first measured limit the run has passed, or None."""
        if self._clock.now() - started > limits.hard_s:
            return LimitKind.TIME
        if meters.observer.memory() > limits.memory_bytes:
            return LimitKind.MEMORY
        if meters.observer.descriptors() > self._config.aggregate_descriptors:
            return LimitKind.DESCRIPTORS
        if _output_size(meters.logs) > self._config.output_bytes:
            return LimitKind.OUTPUT
        return self._disk_limit(disk)

    def _disk_limit(self, disk: DiskReading) -> LimitKind | None:
        """Return the disk limit the latest walk shows as passed, or None."""
        if disk.usage is None:
            return None
        if disk.usage.allocated_bytes > self._config.sandbox_bytes:
            return LimitKind.SANDBOX_BYTES
        if disk.usage.inodes > self._config.sandbox_inodes:
            return LimitKind.SANDBOX_INODES
        return None

    def _facts(
        self, shim_pid: int, before_start: float, marker: str, workspace: PreparedWorkspace
    ) -> RunFacts:
        """Collect what is known about the run before the first look at the table."""
        basics = self._table.basics(shim_pid)
        # A shim that is already unreadable still started after `before_start`.
        start = basics.start_time if isinstance(basics, ProcessBasics) else before_start
        roots = run_folders(Path(workspace.sandbox_dir))
        return RunFacts(
            marker=marker,
            shim=ProcessKey(shim_pid, start),
            group=shim_pid,
            roots=roots,
            remembered=frozenset(),
            protected_pids=never_signalled(self._table),
            protected_keys=self._protected(marker),
            path_until=None,
        )

    def _stop(self, launched: _Launched, logs: Path) -> None:
        """Close the control pipe so the shim ends the group; kill the group if it hangs.

        What the shim still reports while it ends (one line for each look at the process table)
        is read before its end is waited for, so each look is recorded before the shim's end.
        """
        shim = launched.shim
        with contextlib.suppress(OSError):  # already closed on an earlier path
            os.close(launched.control)
        patience = self._config.term_grace_s + self._config.kill_wait_s + SHIM_EXIT_MARGIN_S
        deadline = time.monotonic() + patience
        try:
            try:
                for line in self._drain(shim, deadline):
                    self._record_table_look(launched, line, logs)
            finally:  # the launcher is waited for, whatever became of its reports
                try:
                    self._reap(shim, max(deadline - time.monotonic(), 0.05), logs)
                except ProcessStartError:
                    shim.kill_group()
                    self._reap(shim, self._config.kill_wait_s + SHIM_EXIT_MARGIN_S, logs)
        finally:
            shim.stdout.close()

    def _reap(self, shim: PipedProcess, timeout_s: float, logs: Path) -> None:
        """Wait for the shim; its end record that cannot be written is noted, never raised.

        The cleanup that follows must run whatever the state of the log.
        """
        try:
            shim.wait(timeout_s)
        except WorkLogError as error:
            self._note_log_fault(logs, error)

    @staticmethod
    def _drain(shim: PipedProcess, deadline: float) -> list[str]:
        """Read what the shim reports until it closes its output or the time is up."""
        lines: list[str] = []
        stream = shim.stdout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return lines
            line = stream.read_line(left)
            if not line:  # the end of the output, or no more of it in time
                return lines
            lines.append(line.strip())

    def _record_table_look(self, launched: _Launched, line: str, logs: Path) -> None:
        """Write one record for a `PS <pid> <status> <seconds>` line; other lines are not looks."""
        if not line.startswith(PS_PREFIX):
            return
        fields = line.removeprefix(PS_PREFIX).split()
        try:
            if len(fields) != PS_FIELDS:
                message = (
                    f"the shim reported a look at the process table that cannot be read: {line!r}"
                )
                raise WorkLogError(message)  # noqa: TRY301 - handled by the clause below
            self._ledger.table_look(
                launched.shim_spec,
                launched.shim.process_id,
                ps_pid=int(fields[0]),
                returncode=int(fields[1]),
                duration_s=float(fields[2]),
            )
        except (WorkLogError, ValueError) as error:
            _note(logs, f"a look at the process table could not be recorded: {error}\n")


class _LauncherGoneError(LaunchError):
    """The launcher's reports ended before the end of the worker was among them."""


def _note(logs: Path, text: str) -> None:
    """Append a note to the run's supervisor notes; a note that cannot be written goes to stderr.

    The notes live on the same disk as the work log, so the fault that stopped one stops the other.
    It must not also stop the cleanup of the run.
    """
    try:
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
        descriptor = open_in_sandbox(logs / "supervisor.txt", flags)
        with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
            handle.write(text)
    except OSError as error:
        sys.stderr.write(f"supervisor note lost ({error}): {text}")
