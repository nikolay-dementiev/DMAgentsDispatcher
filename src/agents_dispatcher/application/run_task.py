"""The RunTask use case: one coding task from a repository to a result branch."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace

from agents_dispatcher.application.cleanup_notes import unreadable_notes
from agents_dispatcher.application.errors import (
    DecisionLogError,
    LaunchError,
    RunNotClaimableError,
    RunStoreError,
    WorkLogError,
    WorkspaceError,
    WorkspaceNotGitError,
)
from agents_dispatcher.application.ports import (
    AccountWatch,
    Clock,
    Confinement,
    EgressProxy,
    ExecutionOutcome,
    FinishRecord,
    LogGuard,
    OwnerRegistry,
    PreparedWorkspace,
    ProcessIdentity,
    ReportRenderer,
    ResidualLog,
    RunStore,
    SealedResult,
    StopPoll,
    ToolCallLog,
    Worker,
    WorkerCommand,
    WorkerInvocation,
    WorkerOutcome,
    Workspace,
)
from agents_dispatcher.application.tool_feed import ToolCallFeed
from agents_dispatcher.domain.routing import RunRouting, TaskMode
from agents_dispatcher.domain.run import (
    Limits,
    RunId,
    RunReport,
    RunState,
    TaskSpec,
    TerminalReason,
)
from agents_dispatcher.domain.views import QUARANTINE_PROBLEM


@dataclass
class _LogCause:
    """Why the work log failed during the run, set by the watch loop's poll."""

    text: str | None = None


@dataclass(frozen=True)
class _Job:
    """Everything `_drive` needs about one prepared run."""

    spec: TaskSpec
    run_id: RunId
    prepared: PreparedWorkspace
    limits: Limits
    cli_version: str
    routing: RunRouting
    log_cause: _LogCause = field(default_factory=_LogCause)


OBSERVATION_LOST = "RESOURCE_OBSERVATION_LOST"


@dataclass
class _Cleanup:
    """What the entry point needs to know to clean up, set while the run proceeds."""

    keep_sandbox: bool = False


def _model_claim(
    verdict: WorkerOutcome | None, routing: RunRouting
) -> tuple[str | None, str | None]:
    """Return the model to report and where it comes from.

    A worker that names its model is `reported`. One that cannot (Codex prints no model) gets the
    requested model, labelled `requested`. No verdict at all claims nothing.
    """
    if verdict is None:
        return None, None
    if verdict.model is not None:
        return verdict.model, "reported"
    return routing.model, "requested" if routing.model is not None else None


def _uncertain_notes(outcome: ExecutionOutcome) -> tuple[str, ...]:
    """Return the note that tells a reader the run could not be shown empty."""
    if outcome.unresolved:
        names = ", ".join(f"pid {item.pid}" for item in outcome.unresolved)
        return (f"CLEANUP_UNCERTAIN: a worker process could not be ended or shown gone ({names})",)
    if outcome.cleanup_uncertain:
        return ("CLEANUP_UNCERTAIN: the process table could not be shown empty",)
    return ()


def _invocation(routing: RunRouting) -> WorkerInvocation:
    """Return what the stored routing tells the worker; a row without a model is not guessed at."""
    if routing.model is None or routing.effort is None:
        message = "the run has no model and effort recorded"
        raise LaunchError(message)
    return WorkerInvocation(model=routing.model, effort=routing.effort, mode=routing.mode)


class RunTask:
    """Runs one task through the ports; every collaborator arrives through the constructor."""

    def __init__(  # noqa: PLR0913 - the composition root wires exactly these collaborators
        self,
        *,
        workspace: Workspace,
        egress: EgressProxy,
        worker: Worker,
        confinement: Confinement,
        store: RunStore,
        clock: Clock,
        owners: OwnerRegistry,
        stops: StopPoll,
        renderer: ReportRenderer,
        default_limits: Limits,
        watch: AccountWatch,
        residuals: ResidualLog,
        log_guard: LogGuard,
        tool_log: ToolCallLog,
    ) -> None:
        """Keep the ports and the configured limits."""
        self._workspace = workspace
        self._egress = egress
        self._worker = worker
        self._confinement = confinement
        self._store = store
        self._clock = clock
        self._owners = owners
        self._stops = stops
        self._renderer = renderer
        self._defaults = default_limits
        self._watch = watch
        self._residuals = residuals
        self._log_guard = log_guard
        self._tool_log = tool_log

    def supervise(
        self, spec: TaskSpec, run_id: RunId, supervisor: ProcessIdentity, routing: RunRouting
    ) -> RunReport:
        """Adopt the run that `start` accepted, run it to its end and return the report.

        The claim comes first: it is the acknowledgement `start` waits for. A worktree that
        cannot be made ends the run as FAILED with a report instead of leaving it in STARTING.
        `routing` is the decision stored at accept; it is obeyed, never resolved again.
        """
        ownership = self._owners.hold(run_id)
        try:
            if not self._store.claim(run_id, supervisor):
                message = f"run {run_id.value} is no longer waiting for a supervisor"
                raise RunNotClaimableError(message)
            limits = self._limits(spec)
            try:
                prepared = self._workspace.prepare(spec.repo, run_id)
            except (WorkspaceError, WorkspaceNotGitError) as error:
                return self._fail_before_worktree(spec, run_id, limits, routing, error)
            except WorkLogError as error:  # the git call is a logged process, and the log is gone
                return self._fail_before_worktree(
                    spec, run_id, limits, routing, error, TerminalReason.LOG_UNAVAILABLE
                )
            cleanup = _Cleanup()
            try:
                try:
                    cli_version = self._worker.cli_version()
                except WorkLogError as error:  # reading the version starts a logged process
                    return self._fail_before_worktree(
                        spec, run_id, limits, routing, error, TerminalReason.LOG_UNAVAILABLE
                    )
                self._store.record_workspace(
                    run_id, base_commit=prepared.base_commit, cli_version=cli_version
                )
                return self._drive(
                    _Job(spec, run_id, prepared, limits, cli_version, routing), cleanup
                )
            finally:
                self._workspace.retire(prepared, keep_sandbox=cleanup.keep_sandbox)
        finally:
            ownership.release()

    def _limits(self, spec: TaskSpec) -> Limits:
        """Resolve the limits of a run: the spec's, else the configured defaults."""
        return Limits(
            hard_s=spec.hard_s or self._defaults.hard_s,
            memory_bytes=spec.memory_bytes or self._defaults.memory_bytes,
        )

    def _fail_before_worktree(  # noqa: PLR0913, PLR0917 - the run, its limits and routing, and why it ended
        self,
        spec: TaskSpec,
        run_id: RunId,
        limits: Limits,
        routing: RunRouting,
        error: Exception,
        reason: TerminalReason = TerminalReason.FAILED,
    ) -> RunReport:
        """End a claimed run that could not start its worker, with a report that says why."""
        report = RunReport(
            run_id=run_id,
            state=RunState.TERMINAL,
            terminal_reason=reason,
            repo=spec.repo,
            base_commit=None,
            branch=None,
            commits_on_branch=0,
            worker_cli_version=None,
            worker_model=None,
            worker_model_source=None,
            worker_exit_status=None,
            duration_s=0.0,
            limits_configured=limits,
            limit_hit=None,
            survivors=(),
            result_text="",
            notes=(f"the run workspace could not be prepared: {error}",),
            routing=routing,
        )
        self._store.finish(
            run_id,
            FinishRecord(reason, None, 0, None, None, 0.0, self._renderer.render(report)),
        )
        return report

    def _ended_before_launch(self, job: "_Job") -> RunReport | None:
        """End the run when something rules out the worker: a stop, the log, the account look."""
        run_id = job.run_id
        if self._stops.stop_requested(run_id):
            return self._stopped_early(job)
        unwritable = self._log_guard.unavailable(run_id)
        if unwritable is not None:
            return self._launch_refused(
                job, unwritable, TerminalReason.LOG_UNAVAILABLE, "the work log cannot be written: "
            )
        try:
            refusal = self._watch.before_launch(run_id, job.routing)
        except (DecisionLogError, WorkLogError) as error:
            return self._launch_refused(
                job, str(error), TerminalReason.LOG_UNAVAILABLE, "the work log cannot be written: "
            )
        except RunStoreError as error:
            return self._launch_refused(job, f"the account could not be looked at: {error}")
        if refusal is not None:
            return self._launch_refused(job, f"{refusal.code.value}: {refusal.message}")
        return None

    def _drive(self, job: "_Job", cleanup: "_Cleanup") -> RunReport:
        """Run the worker in the prepared workspace and store the outcome."""
        spec, run_id, prepared = job.spec, job.run_id, job.prepared
        limits, cli_version = job.limits, job.cli_version
        started = self._clock.now()
        early = self._ended_before_launch(job)
        if early is not None:
            return early
        outcome, launch_error = self._execute(job)
        log_notes = self._log_unreadable(run_id, outcome.unreadable)
        watch_notes = () if launch_error else self._look_after(run_id, job.routing)
        verdict = None if launch_error else self._worker.parse(outcome)
        succeeded = verdict is not None and verdict.succeeded
        result_text = verdict.result_text if verdict else ""
        self._store.set_state(run_id, RunState.FINALIZING)
        held = bool(outcome.unresolved) or outcome.cleanup_uncertain
        keep_sandbox = held
        cleanup.keep_sandbox = keep_sandbox
        # A live process could still change files while they are read, so nothing is sealed.
        # A read task has no result branch to seal: it could not change the worktree.
        read_only = job.routing.mode is TaskMode.READ
        seal_note: tuple[str, ...] = ()
        if keep_sandbox or read_only:
            sealed = SealedResult(branch=None, commits_on_branch=0)
        else:
            try:
                sealed = self._workspace.seal(prepared)
            except WorkLogError as error:
                # A process starts only after its record is written, so with a dead log no git
                # can run: the run ends without a branch and says why.
                sealed = SealedResult(branch=None, commits_on_branch=0)
                seal_note = (f"result not sealed: the work log cannot be written: {error}",)
        model, model_source = _model_claim(verdict, job.routing)
        reason = self._reason(
            outcome,
            launch_error,
            succeeded=succeeded,
            log_unavailable=job.log_cause.text is not None,
        )
        duration = self._clock.now() - started
        report = RunReport(
            run_id=run_id,
            state=RunState.TERMINAL,
            terminal_reason=reason,
            repo=spec.repo,
            base_commit=prepared.base_commit,
            branch=sealed.branch,
            commits_on_branch=sealed.commits_on_branch,
            worker_cli_version=cli_version,
            worker_model=model,
            worker_model_source=model_source,
            worker_exit_status=outcome.exit_status,
            duration_s=duration,
            limits_configured=limits,
            limit_hit=outcome.limit_hit,
            survivors=outcome.survivors,
            result_text=result_text,
            notes=(
                *self._notes(
                    prepared, launch_error, sealed, keep_sandbox=keep_sandbox, read_only=read_only
                ),
                *self._end_notes(job, outcome),
                *(_uncertain_notes(outcome)),
                *(unreadable_notes(outcome.unreadable)),
                *(
                    (f"{OBSERVATION_LOST}: {outcome.observation_lost}",)
                    if outcome.observation_lost is not None
                    else ()
                ),
                *seal_note,
                *log_notes,
                *watch_notes,
            ),
            routing=job.routing,
            problem=(OBSERVATION_LOST if outcome.observation_lost is not None else None),
        )
        record = FinishRecord(
            reason,
            sealed.branch,
            sealed.commits_on_branch,
            outcome.limit_hit,
            outcome.exit_status,
            duration,
            self._renderer.render(report),
        )
        if held:
            self._store.quarantine(run_id, record, outcome.unresolved)
            return replace(
                report,
                state=RunState.QUARANTINED,
                terminal_reason=None,
                problem=QUARANTINE_PROBLEM,
            )
        self._store.finish(run_id, record)
        return report

    def _log_unreadable(self, run_id: RunId, names: tuple[str, ...]) -> tuple[str, ...]:
        """Write the unreadable processes to the SDK log; a line that is lost becomes a note."""
        if not names:
            return ()
        try:
            self._residuals.unreadable(run_id, names)
        except DecisionLogError as error:
            return (f"the SDK log could not be written: {error}",)
        return ()

    def _look_after(self, run_id: RunId, routing: RunRouting) -> tuple[str, ...]:
        """Look at the account after the run; a look that cannot be kept becomes a note."""
        try:
            return self._watch.after_run(run_id, routing)
        except (RunStoreError, DecisionLogError, WorkLogError) as error:
            return (f"the account could not be looked at after the run: {error}",)

    def _launch_refused(
        self,
        job: "_Job",
        reason: str,
        terminal: TerminalReason = TerminalReason.FAILED,
        prefix: str = "launch refused: ",
    ) -> RunReport:
        """End a run that was refused just before the launch: nothing ran."""
        report = RunReport(
            run_id=job.run_id,
            state=RunState.TERMINAL,
            terminal_reason=terminal,
            repo=job.spec.repo,
            base_commit=job.prepared.base_commit,
            branch=None,
            commits_on_branch=0,
            worker_cli_version=job.cli_version,
            worker_model=None,
            worker_model_source=None,
            worker_exit_status=None,
            duration_s=0.0,
            limits_configured=job.limits,
            limit_hit=None,
            survivors=(),
            result_text="",
            notes=(
                *job.prepared.notes,
                f"{prefix}{reason}",
            ),
            routing=job.routing,
        )
        self._store.finish(
            job.run_id,
            FinishRecord(terminal, None, 0, None, None, 0.0, self._renderer.render(report)),
        )
        return report

    def _stopped_early(self, job: "_Job") -> RunReport:
        """End a run that was asked to stop before its worker started: nothing to seal."""
        self._store.set_state(job.run_id, RunState.STOPPING)
        report = RunReport(
            run_id=job.run_id,
            state=RunState.TERMINAL,
            terminal_reason=TerminalReason.STOPPED,
            repo=job.spec.repo,
            base_commit=job.prepared.base_commit,
            branch=None,
            commits_on_branch=0,
            worker_cli_version=job.cli_version,
            worker_model=None,
            worker_model_source=None,
            worker_exit_status=None,
            duration_s=0.0,
            limits_configured=job.limits,
            limit_hit=None,
            survivors=(),
            result_text="",
            notes=(
                *job.prepared.notes,
                "stopped before the worker started",
                *self._stop_notes(job.run_id),
            ),
            routing=job.routing,
        )
        self._store.finish(
            job.run_id,
            FinishRecord(
                TerminalReason.STOPPED, None, 0, None, None, 0.0, self._renderer.render(report)
            ),
        )
        return report

    def _end_notes(self, job: "_Job", outcome: ExecutionOutcome) -> tuple[str, ...]:
        """Return the note that says why a stopped run was stopped: the log or a request."""
        if not outcome.stopped:
            return ()
        if job.log_cause.text is not None:
            return (f"the work log cannot be written: {job.log_cause.text}",)
        return self._stop_notes(job.run_id)

    def _stop_notes(self, run_id: RunId) -> tuple[str, ...]:
        """Return the note that says why the run was stopped, when a reason was given."""
        reason = self._stops.stop_reason(run_id)
        return (f"stopped: {reason}",) if reason else ()

    def _notes(
        self,
        prepared: PreparedWorkspace,
        launch_error: LaunchError | None,
        sealed: SealedResult,
        *,
        keep_sandbox: bool,
        read_only: bool,
    ) -> tuple[str, ...]:
        """Collect the report notes in the order a reader needs them."""
        notes = list(prepared.notes)
        notes.extend(f"proxy: {fault}" for fault in self._egress.faults())
        if launch_error is not None:
            notes.append(f"worker did not start: {launch_error}")
        if keep_sandbox:
            notes.append("result not sealed: a worker process is still alive")
        elif read_only:
            notes.append("read task: no result branch")
        elif not sealed.branch:
            notes.append("worker made no changes")
        return tuple(notes)

    def _execute(self, job: "_Job") -> tuple[ExecutionOutcome, LaunchError | None]:
        """Run the worker behind the proxy; the proxy is stopped on every path."""
        spec, run_id, prepared, limits = job.spec, job.run_id, job.prepared, job.limits
        endpoint = self._egress.start(run_id)
        try:
            command = self._with_tool_log(
                self._worker.command(spec.task, prepared, endpoint, _invocation(job.routing)), job
            )
            self._store.set_state(run_id, RunState.RUNNING)
            outcome = self._confinement.run(
                command,
                prepared,
                endpoint,
                limits,
                lambda identity: self._store.set_process(run_id, identity),
                self._stop_poll(run_id, job.log_cause),
                job.routing.mode,
            )
        except WorkLogError as error:
            # RUNNING is stored before the first record of the launch, so a log that is gone by
            # then must end the run here and not at the boundary of the supervisor.
            message = f"the work log cannot be written: {error}"
            job.log_cause.text = str(error)
            return ExecutionOutcome(exit_status=None, stdout=""), LaunchError(message)
        except LaunchError as error:
            return ExecutionOutcome(exit_status=None, stdout=""), error
        finally:
            self._egress.stop()
        return outcome, None

    def _with_tool_log(self, command: WorkerCommand, job: "_Job") -> WorkerCommand:
        """Add a sink that logs the worker's tool calls, or log that none can be read.

        A log that cannot take the note raises `WorkLogError`, which `_execute` turns into the end.
        """
        stream = self._worker.tool_stream()
        if stream is None:
            self._tool_log.unavailable(
                job.run_id, job.routing.provider, "the output of this worker has no tool events"
            )
            return command
        return replace(command, output_sink=ToolCallFeed(stream, self._tool_log, job.run_id))

    def _stop_poll(self, run_id: RunId, log_cause: _LogCause) -> Callable[[], bool]:
        """Return the poll for the watch loop: it marks the run STOPPING on the first request.

        A stop the caller asked for is answered first; only without one is the work log asked,
        and the cause it gives is kept for the report.
        """
        marked = False

        def poll() -> bool:
            nonlocal marked
            if not self._stops.stop_requested(run_id):
                cause = log_cause.text or self._log_guard.unavailable(run_id)
                if cause is None:
                    return False
                log_cause.text = cause
            if not marked:
                self._store.set_state(run_id, RunState.STOPPING)
                marked = True
            return True

        return poll

    @staticmethod
    def _reason(
        outcome: ExecutionOutcome,
        launch_error: LaunchError | None,
        *,
        succeeded: bool,
        log_unavailable: bool,
    ) -> TerminalReason:
        """Map what happened to the reason the run ends with; the order is the precedence.

        A leftover process does not change it: the run is held back and keeps this outcome.
        """
        if launch_error is not None:
            return TerminalReason.LOG_UNAVAILABLE if log_unavailable else TerminalReason.LAUNCH_LOST
        if outcome.limit_hit is not None:
            return TerminalReason.RESOURCE_LIMIT
        if outcome.observation_lost is not None:
            return TerminalReason.FAILED
        if outcome.stopped:
            return TerminalReason.LOG_UNAVAILABLE if log_unavailable else TerminalReason.STOPPED
        if not succeeded:
            return TerminalReason.FAILED
        return TerminalReason.COMPLETED
