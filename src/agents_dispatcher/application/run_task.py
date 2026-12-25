"""The RunTask use case: one coding task from a repository to a result branch."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace

from agents_dispatcher.application.cleanup_notes import added_notes, told, unreadable_notes
from agents_dispatcher.application.errors import (
    DecisionLogError,
    LaunchError,
    RunNotClaimableError,
    WorkLogError,
    WorkspaceError,
)
from agents_dispatcher.application.ports import (
    AccountWatch,
    Clock,
    Confinement,
    EgressEndpoint,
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
from agents_dispatcher.domain.retention import KeptReason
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
    faults: list[str] = field(default_factory=list)  # what failed around the worker


@dataclass(frozen=True)
class _Delivery:
    """What became of the worker's result: sealed, or why it could not be."""

    sealed: SealedResult = field(
        default_factory=lambda: SealedResult(branch=None, commits_on_branch=0)
    )
    failure: str | None = None
    log_dead: bool = False  # the failure was the work log


class _NotStartedError(Exception):
    """A step before the launch failed: no worker was started."""


OBSERVATION_LOST = "RESOURCE_OBSERVATION_LOST"


@dataclass
class _Cleanup:
    """What the entry point needs to know to clean up, set while the run proceeds.

    The sandbox is kept unless the run ended properly and nothing in it is still needed.
    """

    keep_sandbox: bool = True


def _kept_reason(*, undelivered: bool, unread: bool) -> KeptReason | None:
    """Return why the folder of an ending run stays; undelivered outranks unread output.

    A folder with an undelivered result may be its only copy; one kept for unread output is not.
    """
    if undelivered:
        return KeptReason.NOT_DELIVERED
    return KeptReason.OUTPUT_UNREAD if unread else None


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


def _launch_not_made() -> ExecutionOutcome:
    """Return the outcome of a launch that did not happen."""
    return ExecutionOutcome(exit_status=None, stdout="")


def _result_note(
    delivery: _Delivery, outcome: ExecutionOutcome, *, held: bool, read_only: bool
) -> tuple[str, ...]:
    """Return the one sentence that says what became of the result, when a branch does not."""
    if held and outcome.unresolved:
        return ("result not sealed: a worker process is still alive",)
    if held:
        return ("result not sealed: the run could not be shown empty",)
    if read_only:
        return ("read task: no result branch",)
    if delivery.failure is not None:
        return (f"result not sealed: {delivery.failure}",)
    if not delivery.sealed.branch:
        return ("worker made no changes",)
    return ()


def _outcome_notes(outcome: ExecutionOutcome) -> tuple[str, ...]:
    """Return the notes on what was not seen and what failed around the worker."""
    notes = [*_uncertain_notes(outcome), *unreadable_notes(outcome.unreadable)]
    if outcome.observation_lost is not None:
        notes.append(f"{OBSERVATION_LOST}: {outcome.observation_lost}")
    if outcome.log_unavailable is not None:
        notes.append(f"the work log cannot be written: {outcome.log_unavailable}")
    notes.extend(fault for fault in outcome.faults if fault != outcome.observation_lost)
    return tuple(notes)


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
            except WorkLogError as error:  # the git call is a logged process, and the log is gone
                return self._fail_before_worktree(
                    spec, run_id, limits, routing, error, TerminalReason.LOG_UNAVAILABLE
                )
            except Exception as error:  # noqa: BLE001 - told in the report; the run still ends
                return self._fail_before_worktree(spec, run_id, limits, routing, error)
            cleanup = _Cleanup()
            try:
                try:
                    cli_version = self._worker.cli_version()
                except WorkLogError as error:  # reading the version starts a logged process
                    report = self._fail_before_worktree(
                        spec, run_id, limits, routing, error, TerminalReason.LOG_UNAVAILABLE
                    )
                    cleanup.keep_sandbox = False
                    return report
                except Exception as error:  # noqa: BLE001 - nothing of a worker exists yet
                    job = _Job(spec, run_id, prepared, limits, "unknown", routing)
                    cause = f"the version of the worker could not be read: {told(error)}"
                    return self._never_started(job, cleanup, cause)
                job = _Job(spec, run_id, prepared, limits, cli_version, routing)
                try:
                    self._store.record_workspace(
                        run_id, base_commit=prepared.base_commit, cli_version=cli_version
                    )
                except Exception as error:  # noqa: BLE001 - nothing of a worker exists yet
                    cause = f"the run was not recorded: {told(error)}"
                    return self._never_started(job, cleanup, cause)
                return self._drive(job, cleanup)
            finally:
                if self._retire(run_id, prepared, keep_sandbox=cleanup.keep_sandbox):
                    ownership.discard()  # the folder and record are gone: no lock file stays
        finally:
            ownership.release()

    def _retire(self, run_id: RunId, prepared: PreparedWorkspace, *, keep_sandbox: bool) -> bool:
        """Remove what the run no longer needs and say whether its folder went.

        A folder that stays does not change the end of the run.
        """
        try:
            self._workspace.retire(prepared, keep_sandbox=keep_sandbox)
        except Exception as error:  # noqa: BLE001 - the run is over; the log names the folder
            # The text names the file that refused; the notes say what could not be changed.
            reason = "; ".join((f"{type(error).__name__}: {error}", *added_notes(error)))
            self._residuals.folder_kept(run_id, prepared.sandbox_dir, reason)
            return False
        return not keep_sandbox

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
            notes=(
                f"the run workspace could not be prepared: {error}",
                *added_notes(error),  # what could not be undone
            ),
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
        try:
            stop = self._stops.stop_requested(run_id)
        except Exception as error:  # noqa: BLE001 - a stop may be waiting: nothing is started
            return self._launch_refused(job, f"a stop request could not be read: {told(error)}")
        if stop:
            return self._stopped_early(job)
        try:
            unwritable = self._log_guard.unavailable(run_id)
        except Exception as error:  # noqa: BLE001 - told in the report; the run still ends
            return self._launch_refused(job, f"the work log could not be checked: {told(error)}")
        if unwritable is not None:
            return self._launch_refused(
                job, unwritable, TerminalReason.LOG_UNAVAILABLE, "the work log cannot be written: "
            )
        return self._refused_by_account(job)

    def _refused_by_account(self, job: "_Job") -> RunReport | None:
        """End the run when the look at the account before the launch rules it out."""
        try:
            refusal = self._watch.before_launch(job.run_id, job.routing)
        except (DecisionLogError, WorkLogError) as error:
            return self._launch_refused(
                job, str(error), TerminalReason.LOG_UNAVAILABLE, "the work log cannot be written: "
            )
        except Exception as error:  # noqa: BLE001 - told in the report; the run still ends
            return self._launch_refused(job, f"the account could not be looked at: {told(error)}")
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
            cleanup.keep_sandbox = False
            return early
        try:
            outcome, launch_error = self._execute(job)
        except _NotStartedError as error:
            return self._never_started(job, cleanup, str(error))
        log_notes = self._log_unreadable(run_id, outcome.unreadable)
        watch_notes = () if launch_error else self._look_after(run_id, job.routing)
        verdict = None if launch_error else self._verdict(job, outcome)
        unread = outcome.output_unread or (verdict is None and launch_error is None)
        succeeded = verdict is not None and verdict.succeeded and not outcome.output_unread
        result_text = verdict.result_text if verdict else ""
        self._mark(job, RunState.FINALIZING)
        held = bool(outcome.unresolved) or outcome.cleanup_uncertain
        # A live process could still change files while they are read, so nothing is sealed.
        # A read task has no result branch to seal: it could not change the worktree.
        read_only = job.routing.mode is TaskMode.READ
        delivery = _Delivery() if held or read_only else self._deliver(prepared)
        sealed = delivery.sealed
        keep_sandbox = held or unread or delivery.failure is not None
        model, model_source = _model_claim(verdict, job.routing)
        reason = self._reason(
            outcome,
            launch_error,
            succeeded=succeeded,
            log_unavailable=job.log_cause.text is not None,
        )
        # A result that is not on its branch has not been delivered; a limit or a stop stays.
        if delivery.failure is not None and reason is TerminalReason.COMPLETED:
            reason = TerminalReason.LOG_UNAVAILABLE if delivery.log_dead else TerminalReason.FAILED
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
                *self._notes(prepared, launch_error),
                *_result_note(delivery, outcome, held=held, read_only=read_only),
                *self._end_notes(job, outcome),
                *_outcome_notes(outcome),
                *job.faults,
                *((f"the run folder is kept: {prepared.sandbox_dir}",) if keep_sandbox else ()),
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
            _kept_reason(undelivered=delivery.failure is not None, unread=unread),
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
        cleanup.keep_sandbox = keep_sandbox
        return report

    def _never_started(self, job: "_Job", cleanup: "_Cleanup", cause: str) -> RunReport:
        """End a run whose launch could not be made: its sandbox holds nothing of a worker."""
        report = self._launch_refused(job, cause)
        cleanup.keep_sandbox = False
        return report

    def _verdict(self, job: "_Job", outcome: ExecutionOutcome) -> WorkerOutcome | None:
        """Ask the adapter what the worker's output says; an adapter that cannot is noted."""
        try:
            return self._worker.parse(outcome)
        except Exception as error:  # noqa: BLE001 - told in the report; the run still ends
            job.faults.append(f"the output of the worker could not be read: {told(error)}")
            return None

    def _mark(self, job: "_Job", state: RunState) -> None:
        """Record a passing state; a store that refuses it does not change how the run ends."""
        try:
            self._store.set_state(job.run_id, state)
        except Exception as error:  # noqa: BLE001 - a passing state: the run still ends
            job.faults.append(f"the state {state.name} could not be stored: {told(error)}")

    def _deliver(self, prepared: PreparedWorkspace) -> _Delivery:
        """Seal the result onto its branch, or say why that could not be done."""
        try:
            return _Delivery(self._workspace.seal(prepared))
        except WorkLogError as error:
            # A process starts only after its record is written, so with a dead log no git runs.
            return _Delivery(failure=f"the work log cannot be written: {error}", log_dead=True)
        except (WorkspaceError, OSError) as error:
            return _Delivery(failure=str(error))
        except Exception as error:  # noqa: BLE001 - whatever the type, nothing was delivered
            return _Delivery(failure=told(error))

    def _log_unreadable(self, run_id: RunId, names: tuple[str, ...]) -> tuple[str, ...]:
        """Write the unreadable processes to the SDK log; a line that is lost becomes a note."""
        if not names:
            return ()
        try:
            self._residuals.unreadable(run_id, names)
        except Exception as error:  # noqa: BLE001 - told in the report; the run still ends
            return (f"the SDK log could not be written: {told(error)}",)
        return ()

    def _look_after(self, run_id: RunId, routing: RunRouting) -> tuple[str, ...]:
        """Look at the account after the run; a look that cannot be kept becomes a note."""
        try:
            return self._watch.after_run(run_id, routing)
        except Exception as error:  # noqa: BLE001 - told in the report; the run still ends
            return (f"the account could not be looked at after the run: {told(error)}",)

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
                *(f"proxy: {fault}" for fault in self._egress.faults()),
                *job.faults,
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
        self._mark(job, RunState.STOPPING)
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
                *job.faults,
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
        try:
            reason = self._stops.stop_reason(run_id)
        except Exception as error:  # noqa: BLE001 - only a note: the end of the run stays
            return (f"the reason of the stop could not be read: {told(error)}",)
        return (f"stopped: {reason}",) if reason else ()

    def _notes(
        self, prepared: PreparedWorkspace, launch_error: LaunchError | None
    ) -> tuple[str, ...]:
        """Collect the report notes in the order a reader needs them."""
        notes = list(prepared.notes)
        notes.extend(f"proxy: {fault}" for fault in self._egress.faults())
        if launch_error is not None:
            notes.append(f"worker did not start: {launch_error}")
        return tuple(notes)

    def _execute(self, job: "_Job") -> tuple[ExecutionOutcome, LaunchError | None]:
        """Run the worker behind the proxy; the proxy is stopped on every path."""
        try:
            endpoint = self._egress.start(job.run_id)
        except WorkLogError as error:
            return self._launch_lost_to_the_log(job, error)
        except Exception as error:
            message = f"the proxy could not be started: {told(error)}"
            raise _NotStartedError(message) from error
        try:
            return self._launch(job, endpoint)
        finally:
            try:
                self._egress.stop()
            except Exception as error:  # noqa: BLE001 - the run's own end is what is told
                job.faults.append(f"the proxy could not be stopped: {told(error)}")

    def _launch(
        self, job: "_Job", endpoint: EgressEndpoint
    ) -> tuple[ExecutionOutcome, LaunchError | None]:
        """Build the worker's command and run it under the confinement."""
        spec, run_id, prepared = job.spec, job.run_id, job.prepared
        try:
            try:
                command = self._with_tool_log(
                    self._worker.command(spec.task, prepared, endpoint, _invocation(job.routing)),
                    job,
                )
                self._store.set_state(run_id, RunState.RUNNING)
            except (WorkLogError, LaunchError):
                raise
            except Exception as error:
                message = f"the launch could not be prepared: {told(error)}"
                raise _NotStartedError(message) from error
            outcome = self._confinement.run(
                command,
                prepared,
                endpoint,
                job.limits,
                lambda identity: self._store.set_process(run_id, identity),
                self._stop_poll(job),
                job.routing.mode,
            )
        except WorkLogError as error:
            # RUNNING is stored before the first record of the launch, so a log that is gone by
            # then must end the run here and not at the boundary of the supervisor.
            return self._launch_lost_to_the_log(job, error)
        except LaunchError as error:
            return _launch_not_made(), error
        return outcome, None

    @staticmethod
    def _launch_lost_to_the_log(
        job: "_Job", error: WorkLogError
    ) -> tuple[ExecutionOutcome, LaunchError]:
        """Return the end of a launch that the work log made impossible."""
        job.log_cause.text = str(error)
        return _launch_not_made(), LaunchError(f"the work log cannot be written: {error}")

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

    def _stop_poll(self, job: "_Job") -> Callable[[], bool]:
        """Return the poll for the watch loop: it marks the run STOPPING on the first request.

        A stop the caller asked for is answered first; only without one is the work log asked,
        and the cause it gives is kept for the report.
        """
        marked = False
        run_id, log_cause = job.run_id, job.log_cause

        def poll() -> bool:
            nonlocal marked
            if not self._stops.stop_requested(run_id):
                cause = log_cause.text or self._log_guard.unavailable(run_id)
                if cause is None:
                    return False
                log_cause.text = cause
            if not marked:
                marked = True  # asked once: a store that refuses must not hold back the stop
                self._mark(job, RunState.STOPPING)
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
        if outcome.log_unavailable is not None:
            return TerminalReason.LOG_UNAVAILABLE
        if outcome.observation_lost is not None:
            return TerminalReason.FAILED
        if outcome.stopped:
            return TerminalReason.LOG_UNAVAILABLE if log_unavailable else TerminalReason.STOPPED
        return TerminalReason.COMPLETED if succeeded else TerminalReason.FAILED
