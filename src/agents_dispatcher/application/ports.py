"""The ports of the run use case and the plain values that cross them.

Port names follow the architecture draft 4 section 2.7 (ARCH L820-890), narrowed to what
the walking skeleton calls. Paths are plain strings because the inner layers do no I/O.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from agents_dispatcher.domain.attribution import LoggedProcess, ProcessRow, Refusal
from agents_dispatcher.domain.process import ProcessKey
from agents_dispatcher.domain.retention import KeptReason
from agents_dispatcher.domain.routing import (
    Decision,
    Problem,
    ResolvedTask,
    RouteMode,
    RunRouting,
    TaskMode,
)
from agents_dispatcher.domain.run import (
    LimitKind,
    Limits,
    RunId,
    RunReport,
    RunState,
    Survivor,
    TerminalReason,
)
from agents_dispatcher.domain.views import QuarantineInfo, StopDisposition, StopInfo


@dataclass(frozen=True)
class PreparedWorkspace:
    """A run sandbox with a worktree on its own branch, ready for the worker."""

    base_commit: str
    run_id: RunId
    sandbox_dir: str
    worktree_dir: str
    branch_name: str
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class SealedResult:
    """What the worker left: a result branch, or nothing when it changed no file."""

    branch: str | None
    commits_on_branch: int


@dataclass(frozen=True)
class EgressEndpoint:
    """The loopback address of the run's allowlist proxy."""

    host: str
    port: int


@dataclass(frozen=True)
class WorkerCommand:
    """An argument array, an environment, the brief for standard input and a working directory."""

    argv: tuple[str, ...]
    environment: Mapping[str, str]
    stdin: str
    cwd: str
    output_sink: Callable[[str], None] | None = None


@dataclass(frozen=True)
class WorkerInvocation:
    """What the routing decided for one run: the model and effort the worker is started with."""

    model: str
    effort: str
    mode: TaskMode


@dataclass(frozen=True)
class ProcessIdentity:
    """A process group and the start time of its leader; together they survive pid reuse.

    `start_time_s` is None when the leader's start time could not be read; a row without it is
    never trusted to identify a live group.
    """

    pgid: int
    start_time_s: float | None


@dataclass(frozen=True)
class ExecutionOutcome:
    """What the confined execution reports after the worker group is gone or given up on.

    `survivors` names every process the cleanup had to deal with; `unresolved` holds those that
    could not be ended or whose absence could not be observed (empty when the cleanup observed
    the run empty).
    """

    exit_status: int | None
    stdout: str
    survivors: tuple[str, ...] = ()
    unresolved: tuple[Survivor, ...] = ()
    limit_hit: LimitKind | None = None
    stopped: bool = False
    observation_lost: str | None = None
    unreadable: tuple[str, ...] = ()  # later processes whose paths could not be read
    cleanup_uncertain: bool = (
        False  # the table was never shown empty, whether or not a survivor was seen
    )
    faults: tuple[str, ...] = ()  # everything that failed after the start, the first one first
    log_unavailable: str | None = None  # set when the work log broke the watch
    output_unread: bool = False  # the output of the worker could not be read back


@dataclass(frozen=True)
class WorkerOutcome:
    """The worker adapter's reading of the execution outcome."""

    succeeded: bool
    result_text: str
    model: str | None = None


@dataclass(frozen=True)
class AcceptedRun:
    """What `start` records before any supervisor or worktree exists."""

    run_id: RunId
    repo: str
    task: str
    limits: Limits
    routing: RunRouting
    caller_ref: str | None = None


@dataclass(frozen=True)
class FinishRecord:
    """The terminal outcome as stored."""

    terminal_reason: TerminalReason
    branch: str | None
    commits_on_branch: int
    limit_hit: LimitKind | None
    worker_exit_status: int | None
    duration_s: float
    report_json: str
    kept_reason: KeptReason | None = None


class IdGenerator(Protocol):
    """Source of fresh run identifiers."""

    def new_run_id(self) -> RunId:
        """Return an identifier never used before."""
        ...


@dataclass(frozen=True)
class DiskUsage:
    """What a walk of the run area found: allocated bytes and inodes, each inode counted once."""

    allocated_bytes: int
    inodes: int


class DiskWalk(Protocol):
    """Measures the run area; may take long, so it never runs on the watch loop's thread."""

    def measure(self, roots: Sequence[str]) -> DiskUsage:
        """Walk `roots` without following links; raise `OSError` when something cannot be read."""
        ...


class FreeSpace(Protocol):
    """Reads the free space of the filesystem that holds a path."""

    def free_bytes(self, path: str) -> int:
        """Return the bytes an ordinary user can still allocate; raise `OSError` on failure."""
        ...


class StorageGate(Protocol):
    """Decides whether there is room to accept a new run."""

    def require(self) -> None:
        """Return when a run may be accepted; raise `StorageFullError` when it may not."""
        ...


class Clock(Protocol):
    """A monotonic clock that keeps counting while the machine sleeps (ARCH section 4.7)."""

    def now(self) -> float:
        """Return seconds on a suspend-inclusive monotonic scale."""
        ...


@dataclass(frozen=True)
class AcceptStamp:
    """When a run was accepted, on the scale that stands still while the machine sleeps."""

    boot_id: str | None  # awake times compare only within one boot
    awake_s: float


class AwakeClock(Protocol):
    """A monotonic clock that stands still while the machine sleeps (ARCH section 4.7).

    It measures the age of a sample and the intervals of a watch: what is watched sleeps too, so
    nothing gets old meanwhile. Its method has its own name, so that neither clock can be handed
    over for the other.
    """

    def awake_s(self) -> float:
        """Return seconds of awake time on a monotonic scale."""
        ...


class Workspace(Protocol):
    """The Git side of a run (ARCH `GitBroker`, narrowed)."""

    def prepare(self, repo: str, run_id: RunId) -> PreparedWorkspace:
        """Create sandbox and worktree, or raise `WorkspaceNotGitError` having created nothing."""
        ...

    def seal(self, prepared: PreparedWorkspace) -> SealedResult:
        """Publish what the worker left as the result branch."""
        ...

    def retire(self, prepared: PreparedWorkspace, *, keep_sandbox: bool) -> None:
        """Remove the sandbox and its own worktree record, no other; keep both when asked."""
        ...


class EgressProxy(Protocol):
    """The CONNECT allowlist proxy of one run (ARCH `ProxyManager`, narrowed)."""

    def start(self, run_id: RunId) -> EgressEndpoint:
        """Listen on loopback and return the address."""
        ...

    def stop(self) -> None:
        """Stop listening."""
        ...

    def faults(self) -> tuple[str, ...]:
        """Return the listener faults of this run, one text per distinct failure streak."""
        ...


class InspectionLog(Protocol):
    """Records each look of an account inspector: what was looked at and what it showed."""

    def record(
        self, provider: str, look: str, outcome: str, destinations: tuple[str, ...] = ()
    ) -> None:
        """Keep one look; `destinations` are the proxy decisions as `host:port=verdict`."""
        ...


class AccountWatch(Protocol):
    """Looks at the account of a run's provider before the launch and after the run (D7)."""

    def before_launch(self, run_id: RunId, routing: RunRouting) -> Problem | None:
        """Return the refusal that stops the launch, or None."""
        ...

    def after_run(self, run_id: RunId, routing: RunRouting) -> tuple[str, ...]:
        """Record what the account shows now; return notes for the report."""
        ...


@dataclass(frozen=True)
class ToolCall:
    """One thing a worker did with a tool, read from its event stream once it had an outcome."""

    name: str
    detail: str
    exit_code: int | None
    output: str
    failed: bool


class ToolStream(Protocol):
    """Reads a worker's standard output as it grows and returns the tool calls that completed."""

    def feed(self, chunk: str) -> list[ToolCall]:
        """Take the next piece of output, which may end in the middle of a line."""
        ...


class ToolCallLog(Protocol):
    """The work log of the tool calls a worker made."""

    def record(self, run_id: RunId, call: ToolCall) -> None:
        """Write one call; raise `WorkLogError` when it cannot be written."""
        ...

    def unavailable(self, run_id: RunId, worker: str, reason: str) -> None:
        """Write that this worker's calls cannot be read, and why."""
        ...


class Worker(Protocol):
    """One agent CLI behind the worker adapter interface."""

    def cli_version(self) -> str:
        """Return the installed CLI version."""
        ...

    def command(
        self,
        task: str,
        workspace: PreparedWorkspace,
        egress: EgressEndpoint,
        invocation: WorkerInvocation,
    ) -> WorkerCommand:
        """Build the command; the brief goes on standard input."""
        ...

    def parse(self, outcome: ExecutionOutcome) -> WorkerOutcome:
        """Read the execution outcome."""
        ...

    def tool_stream(self) -> ToolStream | None:
        """Return a fresh reader of this worker's tool calls, or None when its output has none."""
        ...


class Confinement(Protocol):
    """Runs a command inside the confinement and cleans up after it (ARCH `Execution`)."""

    def run(  # noqa: PLR0913, PLR0917 - the port carries exactly these inputs
        self,
        command: WorkerCommand,
        workspace: PreparedWorkspace,
        egress: EgressEndpoint,
        limits: Limits,
        on_started: Callable[[ProcessIdentity], None],
        should_stop: Callable[[], bool],
        mode: TaskMode,
    ) -> ExecutionOutcome:
        """Run, watch, stop and sweep; `should_stop` is asked at every scan of the watch loop.

        A READ `mode` confines the worker so that it cannot change the worktree at all.

        Raise `LaunchError` only when the run is shown to have started nothing. Once the worker
        may have started, a fault is part of the outcome, not an exception: the caller learns
        what was seen, what is left and what failed.
        """
        ...


class ReportRenderer(Protocol):
    """Turns a report into the text the store keeps and the commands print."""

    def render(self, report: RunReport) -> str:
        """Return the report text."""
        ...


class RunStore(Protocol):
    """The durable run record."""

    def claim(self, run_id: RunId, supervisor: ProcessIdentity) -> bool:
        """Move ACCEPTED to STARTING for this supervisor; False when the run was not ACCEPTED."""
        ...

    def record_workspace(self, run_id: RunId, *, base_commit: str, cli_version: str) -> None:
        """Store the facts the supervisor learns once the worktree exists."""
        ...

    def set_state(self, run_id: RunId, state: RunState) -> None:
        """Store a state change."""
        ...

    def set_process(self, run_id: RunId, identity: ProcessIdentity) -> None:
        """Store the worker group identity."""
        ...

    def finish(self, run_id: RunId, record: FinishRecord) -> None:
        """Store the terminal outcome and the state TERMINAL."""
        ...

    def quarantine(
        self,
        run_id: RunId,
        record: FinishRecord,
        survivors: Sequence[Survivor],
        *,
        path_until: float | None = None,
    ) -> None:
        """Hold the run in QUARANTINED with its survivors and the outcome it would have ended as.

        `path_until` bounds a later re-check's folder rule; None means the time of this call.
        """
        ...


@dataclass(frozen=True)
class RunSnapshot:
    """A run as the read side sees it (the stored row, without process details)."""

    run_id: RunId
    task: str
    state: RunState
    terminal_reason: TerminalReason | None
    branch: str | None
    revision: int
    stop: StopInfo | None
    report_json: str | None
    fault: str | None
    routing: RunRouting
    quarantine: QuarantineInfo | None = None
    caller_ref: str | None = None


class RepositoryCheck(Protocol):
    """Checks a repository before a run is created."""

    def require_git(self, repo: str) -> None:
        """Raise `WorkspaceNotGitError` unless `repo` is a Git working tree; create nothing."""
        ...


class SupervisorLauncher(Protocol):
    """Starts the detached supervisor of one run and hands it the brief."""

    def launch(self, run_id: RunId, brief: str) -> None:
        """Start the supervisor; raise `LaunchError` when it cannot be started."""
        ...


class StartStore(Protocol):
    """The store operations `start` uses."""

    def accept(self, run: AcceptedRun, *, capacity: int | None = None) -> None:
        """Store a new run in state ACCEPTED.

        With `capacity`, refuse with `CapacityContendedError` when the run's provider already
        holds that many non-terminal runs; the count and the insert are one transaction.
        """
        ...

    def find(self, run_id: RunId) -> RunSnapshot | None:
        """Return the run, or None."""
        ...

    def finish_unclaimed(self, run_id: RunId, record: FinishRecord) -> bool:
        """Close a run nobody took over; False when it is no longer ACCEPTED."""
        ...


class RunReader(Protocol):
    """Read access to stored runs."""

    def find(self, run_id: RunId) -> RunSnapshot | None:
        """Return the run, or None when no run has this identifier."""
        ...


class StopPoll(Protocol):
    """Tells the supervisor whether someone asked for the run to stop."""

    def stop_requested(self, run_id: RunId) -> bool:
        """Return whether a stop request is recorded for the run."""
        ...

    def stop_reason(self, run_id: RunId) -> str | None:
        """Return the reason given with the stop request, or None when there is none."""
        ...


@dataclass(frozen=True)
class ProcessSpec:
    """One process the SDK starts: what to run, where, with what, and for whom.

    `environment` is the whole environment of the child, or None to inherit this process's; the
    starter adds the process id to it. `component` names the part of the SDK that asks and is
    written in the work log; `run_id` ties the records to a run.
    """

    component: str
    argv: tuple[str, ...]
    cwd: str | None = None
    environment: Mapping[str, str] | None = None
    stdin: bytes | None = None
    timeout_s: float | None = None
    run_id: str | None = None
    pass_fds: tuple[int, ...] = ()


DIGEST_HEAD_BYTES = 65536  # how much of the start of an output a digest keeps for an excerpt


@dataclass(frozen=True)
class OutputDigest:
    """An output described without holding it: its whole size and hash, and its first bytes."""

    size: int
    sha256: str
    head: bytes


@dataclass(frozen=True)
class ProcessResult:
    """What a finished process left: its exit status and everything it wrote."""

    returncode: int
    stdout: bytes
    stderr: bytes


class StartedProcess(Protocol):
    """A process that runs on its own after it was started; nobody waits for it."""

    @property
    def pid(self) -> int:
        """Return the process id of the child."""
        ...

    def hand_over(self, data: bytes, timeout_s: float) -> None:
        """Write all of `data` to its standard input within the bound, then close the input.

        When that fails, or is interrupted, the child is killed before its input is closed, so it
        never sees the end of a part of the data; `ProcessStartError` is raised on a failure.
        """
        ...


class LineStream(Protocol):
    """The standard output of a piped process: lines of text that can be waited for.

    The stream alone holds what was read and not yet offered, so a caller never waits on the
    descriptor itself: a line that is already held there would not wake it.
    """

    def read_line(self, timeout_s: float) -> str | None:
        """Return the next complete line with its line feed, waiting at most `timeout_s`.

        Return `None` when no complete line arrived in that time, and an empty string at the
        end of the stream. Part of a line is never returned.
        """
        ...

    def close(self) -> None:
        """Close the stream."""
        ...


class PipedProcess(Protocol):
    """A process with a text pipe on each side that the caller feeds, reads and waits for."""

    @property
    def pid(self) -> int:
        """Return the process id of the child, which leads a session of its own."""
        ...

    @property
    def process_id(self) -> str:
        """Return the id the starter gave the child, the one in its environment and its records."""
        ...

    @property
    def stdout(self) -> LineStream:
        """Return what the child writes to its standard output."""
        ...

    def send(self, text: str) -> None:
        """Write all of `text` to its standard input and close the input."""
        ...

    def wait(self, timeout_s: float) -> int:
        """Return its exit status, or raise `ProcessStartError` when it does not end in time.

        A negative status is the signal that ended it. The end record is written once, when the
        status is first known.
        """
        ...

    def kill_group(self) -> None:
        """Kill its whole process group; a group that is already gone is fine."""
        ...


class ProcessStarter(Protocol):
    """The one place that starts a process; each start and each end is written to the work log."""

    def run(self, spec: ProcessSpec) -> ProcessResult:
        """Start the process, wait for it and return its result.

        Raises `WorkLogError` before any process exists when the start record cannot be written,
        and `ProcessStartError` when the process cannot be started or does not end in time.
        """
        ...

    def start_piped(self, spec: ProcessSpec) -> PipedProcess:
        """Start the process in a session of its own with text pipes on input and output.

        The descriptors in `spec.pass_fds` stay open in the child. The caller waits for it.
        Raises `WorkLogError` before any process exists when the start record cannot be written.
        """
        ...

    def start_detached(self, spec: ProcessSpec) -> StartedProcess:
        """Start the process in a session of its own with a pipe on standard input; do not wait.

        Its output is discarded. The start and started records are written, the end record is
        not: the caller may be gone before the child ends, so its end belongs to whoever waits.
        Raises `WorkLogError` before any process exists when the start record cannot be written.
        """
        ...


class ProcessLedger(Protocol):
    """Writes the work-log records of one process: before it starts, once it runs, when it ends."""

    def starting(self, spec: ProcessSpec, process_id: str, env_names: Sequence[str]) -> None:
        """Record the intent to start; raises `WorkLogError` and then no process may be started."""
        ...

    def started(
        self, spec: ProcessSpec, process_id: str, pid: int, start_time_s: float | None
    ) -> None:
        """Record the pid and the start time of the process that now exists."""
        ...

    def table_look(
        self,
        spec: ProcessSpec,
        process_id: str,
        *,
        ps_pid: int,
        returncode: int,
        duration_s: float,
    ) -> None:
        """Record one run of `ps` that the process `process_id` made, written after the fact."""
        ...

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
        """Record how the process ended: exit or signal, duration, size, hash, a bounded excerpt.

        `None` says the output could not be read, so no size or hash is claimed.
        """
        ...


class LogGuard(Protocol):
    """Tells the supervisor whether the work log of a run can still be written."""

    def unavailable(self, run_id: RunId) -> str | None:
        """Return why the run's log cannot be written and the policy allows no more, else None.

        Under `buffered_active` a failing log is still allowed for a bounded time; the answer
        stays None until that allowance is used up.
        """
        ...


class StopRegistry(Protocol):
    """Records stop requests atomically with the check of the run state."""

    def request_stop(self, run_id: RunId, reason: str) -> StopDisposition | None:
        """Record the request when it is effective; return what it met, None for an unknown run."""
        ...


class Ownership(Protocol):
    """The held ownership of one run."""

    def release(self) -> None:
        """Give the run up; ending the process does the same."""
        ...

    def discard(self) -> None:
        """Remove what marks the run as owned, once nothing of it is left to clean up."""
        ...


class OwnerRegistry(Protocol):
    """Lets exactly one supervisor own a run at a time."""

    def hold(self, run_id: RunId) -> Ownership:
        """Take the ownership, or raise when the run already has a live owner."""
        ...


class OwnerProbe(Protocol):
    """Tells whether a run still has a live supervisor."""

    def owner_alive(self, run_id: RunId) -> bool:
        """Return whether some process holds the run's ownership."""
        ...


class OwnerWatch(OwnerProbe, Protocol):
    """Tells whether a run has a live supervisor and, if not, when it last showed one."""

    def last_alive(self, run_id: RunId) -> float | None:
        """Return when the owner last showed a sign of life, None when nothing is known.

        It is a lower bound of the time the owner died: the owner was alive at that moment.
        """
        ...


class RunSweeper(Protocol):
    """Closes every run that was abandoned."""

    def sweep(self) -> list[RunId]:
        """Stop and close each unfinished run that has no live owner; return their ids."""
        ...


class OrphanCloser(Protocol):
    """Closes a run whose supervisor is gone."""

    def close_if_orphaned(self, run_id: RunId) -> bool:
        """Close the run as ORPHANED when it is unfinished and has no live owner."""
        ...


class Sleeper(Protocol):
    """Waits for real time to pass."""

    def sleep(self, seconds: float) -> None:
        """Block for about `seconds`."""
        ...


@dataclass(frozen=True)
class Sighting:
    """One process of a run that a cleanup round saw, and why it belongs to the run."""

    pid: int
    ppid: int
    pgid: int
    start_time: float
    sources: tuple[str, ...]


class CleanupObserver(Protocol):
    """Tells the work log what a cleanup looked at and what it signalled."""

    def looked(self, marker: str, round_number: int, sightings: Sequence[Sighting]) -> None:
        """Write one observation per sighting; `DecisionLogError` when one cannot be written."""
        ...

    def signalled(self, marker: str, key: ProcessKey, signal: str, result: "SignalResult") -> None:
        """Write one signal and what came of it."""
        ...

    def refused(self, marker: str, refusal: Refusal) -> None:
        """Write that a logged process was not signalled, and why."""
        ...


@dataclass(frozen=True)
class LoggedProcesses:
    """The processes a run's work log says were started, and why the log was not read whole."""

    processes: tuple[LoggedProcess, ...]
    problem: str | None = None


class ProcessLogReader(Protocol):
    """Reads back the processes a run's work log says the SDK started."""

    def logged(self, run_id: RunId) -> LoggedProcesses:
        """Return what the log of the run says; a log that cannot be read adds nothing."""
        ...


class BootIdentity(Protocol):
    """The identity of the boot that is running now."""

    def boot_id(self) -> str | None:
        """Return the boot id, or None when this machine gives none."""
        ...


class SignalResult(Enum):
    """What came of a signal to one identified process."""

    SENT = "SENT"
    GONE = "GONE"  # the process had ended
    CHANGED = "CHANGED"  # the pid now belongs to another process; nothing was sent
    DENIED = "DENIED"  # the process exists but may not be signalled by this user


@dataclass(frozen=True)
class CensusSnapshot:
    """One look at the process table; `complete` is False when part of it could not be read."""

    rows: tuple[ProcessRow, ...]
    complete: bool
    unread: int = 0  # live processes that could not be read; 0 too when there was no list


class ProcessCensus(Protocol):
    """Looks at the process table."""

    def look(
        self, *, paths: bool, marker_since: float | None = None, newer_only: bool = False
    ) -> CensusSnapshot:
        """Return every process of this user; `paths` adds working directories and open files.

        With `newer_only`, a process older than `marker_since` is listed by what the table itself
        says of it: neither its environment nor its paths are read.

        A process that started before `marker_since` cannot carry the run marker, so its
        unreadable environment does not make the look incomplete.
        """
        ...

    def footprint(self, pid: int) -> int | None:
        """Return the physical footprint in bytes, or None when the process is gone."""
        ...


class Signaller(Protocol):
    """Sends signals to processes named by identity, never by pid alone."""

    def stop(self, key: ProcessKey) -> SignalResult:
        """Pause the process if it is still the one named."""
        ...

    def kill(self, key: ProcessKey) -> SignalResult:
        """End the process if it is still the one named."""
        ...


class TaskResolving(Protocol):
    """Turns a task type name into a resolved task."""

    def resolve(self, task_type: str | None) -> ResolvedTask:
        """Resolve the task type, or raise when it is unknown or may not write."""
        ...


class TaskRouting(Protocol):
    """Walks the chain of a resolved task and decides."""

    def route(
        self,
        task: ResolvedTask,
        *,
        only: str | None = None,
        contended: frozenset[str] = frozenset(),
    ) -> Decision:
        """Decide the task; `only` restricts the walk to one provider.

        Providers in `contended` are refused as full, whatever their count says.
        """
        ...


class Occupancy(Protocol):
    """How many non-terminal runs a provider holds."""

    def active(self, provider: str) -> int:
        """Return the number of non-terminal runs of `provider`."""
        ...


class DecisionLog(Protocol):
    """Keeps a line for every routing decision, whether or not a run follows."""

    def record(self, task: ResolvedTask, decision: Decision, mode: RouteMode) -> None:
        """Write the decision; raise `DecisionLogError` when it cannot be written."""
        ...


@dataclass(frozen=True)
class HeldRun:
    """A run the quarantine commands may act on, as the ledger shows it."""

    run_id: RunId
    state: RunState
    repo: str
    base_commit: str | None
    mode: TaskMode
    released_at: float | None
    absence_verified_at: float | None


@dataclass(frozen=True)
class AbsenceResult:
    """What a fresh look at a held run found: nothing, or the processes still alive."""

    empty: bool
    survivors: tuple[Survivor, ...]
    unreadable: tuple[str, ...] = ()  # later processes whose paths could not be read
    residual: tuple[str, ...] = ()  # processes outside the run that hold a path in its folder
    notes: tuple[str, ...] = ()  # what the look could not do, for example read the work log


class QuarantineLedger(Protocol):
    """The durable side of the quarantine commands."""

    def held(self, run_id: RunId) -> HeldRun | None:
        """Return the run, or None when it is unknown."""
        ...

    def pending(self, run_id: RunId) -> FinishRecord | None:
        """Return what the run would have ended as, or None when none is kept."""
        ...

    def settle(self, run_id: RunId, record: FinishRecord, *, verified_at: float) -> None:
        """End a quarantined run with `record` and note when its absence was verified."""
        ...

    def release(
        self, run_id: RunId, record: FinishRecord, *, note: str, released_at: float
    ) -> None:
        """End a quarantined run as released by the owner, without verified absence."""
        ...

    def mark_verified(self, run_id: RunId, *, verified_at: float) -> None:
        """Note that a released run's processes were shown gone."""
        ...

    def awaiting(self) -> list[RunId]:
        """Return the quarantined runs and the released runs whose absence is not verified."""
        ...


class AbsenceLook(Protocol):
    """Looks again for the processes of a held run, ending those that belong to it."""

    def look(self, run_id: RunId) -> AbsenceResult:
        """Run the cleanup rounds over what is stored about the run."""
        ...


class KeptWorkspace(Protocol):
    """The sandbox a held run left behind."""

    def seal(self, run: HeldRun) -> SealedResult:
        """Publish what the worker left as the result branch."""
        ...

    def remove(self, run: HeldRun) -> None:
        """Remove the worktree and the sandbox."""
        ...


class ReportAmender(Protocol):
    """Rewrites a stored report with the facts that came later."""

    def amend(  # noqa: PLR0913 - the facts a report gains later
        self,
        report_json: str,
        *,
        branch: str | None,
        commits: int,
        notes: Sequence[str],
        resolved: bool,
        reason: TerminalReason,
    ) -> str:
        """Return the report with the result branch, its commits, its end and more notes.

        With `resolved` the notes that held only while the run was held back are dropped and its
        problem is closed; without it the report keeps saying the processes may still be alive.
        """
        ...


class ResidualLog(Protocol):
    """The SDK log of processes a run could not rule out."""

    def unreadable(self, run_id: RunId, names: tuple[str, ...]) -> None:
        """Write one line per process whose paths could not be read; raise `DecisionLogError`."""
        ...

    def held(self, run_id: RunId, names: tuple[str, ...]) -> None:
        """Write one line per process spared because it started outside the run's life."""
        ...

    def unseen(self, run_id: RunId) -> None:
        """Write one line saying that no sign of life of the run could be found."""
        ...

    def folder_kept(self, run_id: RunId, folder: str, reason: str) -> None:
        """Write one line naming a run folder whose removal failed, or its record's, and why."""
        ...


class QuarantineEvents(Protocol):
    """The SDK log of the quarantine commands."""

    def record(self, line: str) -> None:
        """Append one line."""
        ...
