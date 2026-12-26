"""Fakes and builders for the command-line tests: services that answer from a script."""

import io
import json
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from types import TracebackType

from agents_dispatcher.adapters.system.thread_warnings import ThreadWarnings
from agents_dispatcher.application.errors import StartFailedAfterAcceptError
from agents_dispatcher.application.log_read import LogAnswer, LogResult, Problems
from agents_dispatcher.application.quarantine_resolution import Resolution
from agents_dispatcher.application.run_listing import ListedRun, RunListing, RunListingService
from agents_dispatcher.application.run_queries import ReportResult, WaitResult
from agents_dispatcher.application.services import Services
from agents_dispatcher.application.settings_admin import SettingEntry, SettingsAdmin, SettingsView
from agents_dispatcher.application.storage_report import StorageReport, Totals
from agents_dispatcher.domain.routing import Recommendation, TaskMode
from agents_dispatcher.domain.run import (
    LimitKind,
    Limits,
    RunId,
    RunReport,
    RunState,
    TaskSpec,
    TerminalReason,
)
from agents_dispatcher.domain.views import (
    QuarantineInfo,
    RunSummary,
    StatusView,
    StopDisposition,
    StopInfo,
    StopReceipt,
)
from agents_dispatcher.interfaces.cli.app import main
from agents_dispatcher.interfaces.cli.services import InterruptFlag
from tests.support.cli_exit_check import assert_listed
from tests.support.cli_schema_check import assert_conforms
from tests.support.quiet import NoAttention
from tests.support.routing import ROUTING
from tests.support.run_spies import BASE, RUN_ID


def make_report(reason: TerminalReason, *, limit: LimitKind | None = None) -> RunReport:
    """Build a terminal report with the given reason."""
    return RunReport(
        run_id=RUN_ID,
        state=RunState.TERMINAL,
        terminal_reason=reason,
        repo="/work/example",
        base_commit=BASE,
        branch=RUN_ID.branch_name if reason is TerminalReason.COMPLETED else None,
        commits_on_branch=1 if reason is TerminalReason.COMPLETED else 0,
        worker_cli_version="2.1.304",
        worker_model="claude-sonnet-5-5",
        worker_model_source="reported",
        worker_exit_status=0,
        duration_s=1.5,
        limits_configured=Limits(hard_s=60.0, memory_bytes=1024),
        limit_hit=limit,
        survivors=(),
        result_text="the worker said this",
        notes=("uncommitted changes in the repository are not included",),
        routing=ROUTING,
    )


def report_text(report: RunReport) -> str:
    """Return the stored text form of a report, as the store keeps it."""
    return json.dumps(report.as_dict(), indent=2)


def make_summary(
    state: RunState = RunState.STARTING, reason: TerminalReason | None = None
) -> RunSummary:
    """Build a run summary."""
    return RunSummary(
        run_id=RUN_ID,
        task="add a function",
        state=state,
        reason=reason,
        branch=None,
        routing=ROUTING,
    )


def make_status(
    state: RunState = RunState.RUNNING,
    reason: TerminalReason | None = None,
    stop: StopInfo | None = None,
    quarantine: QuarantineInfo | None = None,
) -> StatusView:
    """Build a status view."""
    return StatusView(
        run=make_summary(state, reason),
        revision=3,
        owner_alive=True,
        stop=stop,
        quarantine=quarantine,
    )


def ended(reason: TerminalReason) -> WaitResult:
    """Return a wait result for a run that ended with `reason`."""
    return WaitResult(ready=True, status=make_status(RunState.TERMINAL, reason))


PENDING = WaitResult(ready=False, status=make_status())
Step = WaitResult | Exception | Callable[[], WaitResult]


class FixedVersion:
    """A version source for tests that never read the version."""

    def installed_version(self) -> str | None:
        """Return a fixed version."""
        return "9.9.9-test"


class Flag:
    """An interrupt flag the test raises by hand."""

    def __init__(self) -> None:
        """Start lowered."""
        self.value = False
        self.signals = 0

    def raised(self) -> bool:
        """Say whether the interrupt arrived."""
        return self.value or self.signals > 0

    def count(self) -> int:
        """Say how many interrupts arrived; `value` alone stands for one."""
        return max(self.signals, 1 if self.value else 0)


class Scope(AbstractContextManager[InterruptFlag]):
    """An interrupt scope that hands out one flag and counts how often it was entered."""

    def __init__(self) -> None:
        """Create the flag."""
        self.flag = Flag()
        self.entered = 0
        self.left = 0

    def __call__(self) -> "Scope":
        """Return the context manager."""
        return self

    def __enter__(self) -> InterruptFlag:
        """Count the entry and return the flag."""
        self.entered += 1
        return self.flag

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Count the exit."""
        self.left += 1


def after_accept(error: Exception) -> StartFailedAfterAcceptError:
    """Return a failure as `start` raises it once it has stored the run."""
    return StartFailedAfterAcceptError(RUN_ID, error)


@dataclass
class FakeStart:
    """Answers `start` with a summary or raises."""

    result: RunSummary | Recommendation = field(default_factory=make_summary)
    error: BaseException | None = None
    specs: list[TaskSpec] = field(default_factory=list)
    probes: list[Callable[[], bool] | None] = field(default_factory=list)

    def start(
        self, spec: TaskSpec, should_stop: Callable[[], bool] | None = None
    ) -> RunSummary | Recommendation:
        """Record the specification and the stop probe, then raise or answer."""
        self.specs.append(spec)
        self.probes.append(should_stop)
        if self.error is not None:
            raise self.error
        return self.result


@dataclass
class FakeStatus:
    """Answers `status` with a view or raises."""

    result: StatusView = field(default_factory=make_status)
    error: Exception | None = None
    asked: list[RunId] = field(default_factory=list)

    def status(self, run_id: RunId) -> StatusView:
        """Record the question, then raise or answer."""
        self.asked.append(run_id)
        if self.error is not None:
            raise self.error
        return self.result


@dataclass
class FakeStop:
    """Answers `stop` with a receipt or raises."""

    disposition: StopDisposition = StopDisposition.EFFECTIVE
    error: Exception | None = None
    calls: list[tuple[RunId, str]] = field(default_factory=list)

    def stop(self, run_id: RunId, reason: str) -> StopReceipt:
        """Record the request, then raise or answer."""
        self.calls.append((run_id, reason))
        if self.error is not None:
            raise self.error
        return StopReceipt(run_id=run_id, disposition=self.disposition)


@dataclass
class FakeQuarantine:
    """Answers `resolve` and `release` with a scripted resolution or raises."""

    result: Resolution | None = None
    error: Exception | None = None
    resolved: list[RunId] = field(default_factory=list)
    released: list[tuple[RunId, str]] = field(default_factory=list)

    def resolve(self, run_id: RunId) -> Resolution:
        """Record the request, then raise or answer."""
        self.resolved.append(run_id)
        return self._answer()

    def release(self, run_id: RunId, *, confirm: str) -> Resolution:
        """Record the request and its confirmation, then raise or answer."""
        self.released.append((run_id, confirm))
        return self._answer()

    def _answer(self) -> Resolution:
        """Raise the scripted error or return the scripted resolution."""
        if self.error is not None:
            raise self.error
        assert self.result is not None  # noqa: S101 - a test that forgot to script the answer
        return self.result


@dataclass
class FakeWait:
    """Answers `wait` from a script; the last step repeats."""

    steps: list[Step] = field(default_factory=lambda: [ended(TerminalReason.COMPLETED)])
    calls: list[tuple[RunId, float | None]] = field(default_factory=list)
    stop_probes: list[Callable[[], bool] | None] = field(default_factory=list)
    cost: Callable[[float | None], None] | None = None

    def wait(
        self,
        run_id: RunId,
        timeout_s: float | None,
        should_stop: Callable[[], bool] | None = None,
    ) -> WaitResult:
        """Record the call, spend the configured time, then play the next step."""
        self.calls.append((run_id, timeout_s))
        self.stop_probes.append(should_stop)
        if self.cost is not None:
            self.cost(timeout_s)
        step = self.steps.pop(0) if len(self.steps) > 1 else self.steps[0]
        if isinstance(step, Exception):
            raise step
        if isinstance(step, WaitResult):
            return step
        return step()


@dataclass
class FakeReport:
    """Answers `report` with a result or raises."""

    result: ReportResult = field(
        default_factory=lambda: ReportResult(
            report_json=report_text(make_report(TerminalReason.COMPLETED)), pending=None
        )
    )
    error: Exception | None = None
    asked: list[RunId] = field(default_factory=list)

    def report(self, run_id: RunId) -> ReportResult:
        """Record the question, then raise or answer."""
        self.asked.append(run_id)
        if self.error is not None:
            raise self.error
        return self.result


@dataclass
class FakeSettingsAdmin:
    """The settings of an account, answered from a script; records what was asked."""

    entries: tuple[SettingEntry, ...] = ()
    path: str = "/home/example/.config/agents-dispatcher/settings.toml"
    exists: bool = False
    error: Exception | None = None
    asked: list[bool] = field(default_factory=list)
    init_error: Exception | None = None
    init_calls: int = 0

    def init(self) -> str:
        """Record the call, then raise or answer with the path the file was made at."""
        self.init_calls += 1
        if self.init_error is not None:
            raise self.init_error
        return self.path

    def show(self, *, effective: bool) -> SettingsView:
        """Record the question, then raise or answer."""
        self.asked.append(effective)
        if self.error is not None:
            raise self.error
        return SettingsView(self.path, self.exists, effective, self.entries)


@dataclass
class FakeRunListing:
    """The stored runs of an account, answered from a script; records every question."""

    runs: tuple[ListedRun, ...] = ()
    truncated: bool = False
    error: Exception | None = None
    asked: list[dict[str, object]] = field(default_factory=list)

    def recent(
        self,
        *,
        state: RunState | None = None,
        provider: str | None = None,
        task_type: str | None = None,
        caller_ref: str | None = None,
        limit: int | None = None,
    ) -> RunListing:
        """Record the question, then raise or answer with the scripted runs."""
        self.asked.append(
            {
                "state": state,
                "provider": provider,
                "task_type": task_type,
                "caller_ref": caller_ref,
                "limit": limit,
            }
        )
        if self.error is not None:
            raise self.error
        used = 20 if limit is None else limit
        return RunListing(self.runs, used, self.truncated)


@dataclass
class FakeStorageReading:
    """Answers `storage` and `gc` with one report, or fails."""

    answer: StorageReport = field(
        default_factory=lambda: StorageReport((), Totals(0, 0, 0, 0, 0), ())
    )
    error: Exception | None = None

    def report(self) -> StorageReport:
        """Return the report."""
        if self.error is not None:
            raise self.error
        return self.answer


@dataclass
class FakeStorageRemoval:
    """Answers `gc --apply` with one report and remembers the age it was given."""

    answer: StorageReport = field(
        default_factory=lambda: StorageReport((), Totals(0, 0, 0, 0, 0), ())
    )
    older_than: list[float | None] = field(default_factory=list)

    def apply(self) -> StorageReport:
        """Return the report."""
        return self.answer


@dataclass
class FakeLogReading:
    """The work log of an account, answered from a script; records every question."""

    answer: LogAnswer = field(
        default_factory=lambda: LogAnswer(
            (),
            truncated=False,
            bytes_bound_hit=False,
            damaged=Problems(),
            unknown_version=Problems(),
            notes=(),
            files_listed=1,
        )
    )
    error: Exception | None = None
    asked: list[dict[str, object]] = field(default_factory=list)
    cancel_check: Callable[[], bool] | None = None

    def read(  # noqa: PLR0913 - the filters of one question and the cancel check
        self,
        *,
        run_id: object = None,
        since: float | None = None,
        until: float | None = None,
        component: str | None = None,
        limit: int | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> LogResult:
        """Record the question, then raise or answer with the scripted answer."""
        self.cancel_check = cancelled
        self.asked.append(
            {
                "run_id": getattr(run_id, "value", None),
                "since": since,
                "until": until,
                "component": component,
                "limit": limit,
            }
        )
        if self.error is not None:
            raise self.error
        return LogResult(self.answer, 200 if limit is None else limit)


def listed_run(
    *,
    run_id: str = RUN_ID.value,
    task: str = "add a greeting file",
    state: RunState = RunState.TERMINAL,
    reason: TerminalReason | None = TerminalReason.COMPLETED,
    finished_at: float | None = 1_700_000_072.0,
) -> ListedRun:
    """Return one run as a list shows it; the times are 2023-11-14 UTC."""
    return ListedRun(
        run_id=RunId(run_id),
        task=task,
        task_type="implement",
        mode=TaskMode.WRITE,
        provider="anthropic",
        state=state,
        reason=reason,
        branch=RunId(run_id).branch_name,
        accepted_at=1_700_000_000.0,
        finished_at=finished_at,
    )


class SpyActions:
    """Remembers the actions the command line recorded; can be told to fail."""

    def __init__(self) -> None:
        """Start with nothing recorded."""
        self.recorded: list[tuple[str, dict[str, object]]] = []
        self.error: Exception | None = None

    def record(self, action: str, data: Mapping[str, object]) -> None:
        """Remember one action, or raise the error the test set."""
        if self.error is not None:
            raise self.error
        self.recorded.append((action, dict(data)))


@dataclass
class Book:
    """All fakes of one command run, the services built from them and the scope."""

    start: FakeStart = field(default_factory=FakeStart)
    status: FakeStatus = field(default_factory=FakeStatus)
    stop: FakeStop = field(default_factory=FakeStop)
    wait: FakeWait = field(default_factory=FakeWait)
    report: FakeReport = field(default_factory=FakeReport)
    quarantine: FakeQuarantine = field(default_factory=FakeQuarantine)
    scope: Scope = field(default_factory=Scope)
    actions: SpyActions = field(default_factory=SpyActions)
    settings_admin: FakeSettingsAdmin = field(default_factory=FakeSettingsAdmin)
    run_listing: FakeRunListing = field(default_factory=FakeRunListing)
    log_reading: FakeLogReading = field(default_factory=FakeLogReading)
    storage_reading: FakeStorageReading = field(default_factory=FakeStorageReading)
    storage_removal: FakeStorageRemoval = field(default_factory=FakeStorageRemoval)
    factory_error: Exception | None = None
    factory_calls: int = 0
    admin_factory_error: Exception | None = None
    admin_factory_calls: int = 0
    listing_factory_error: Exception | None = None
    listing_factory_calls: int = 0

    def admin(self) -> SettingsAdmin:
        """Build the settings reader; count the call and fail when the test says so."""
        self.admin_factory_calls += 1
        if self.admin_factory_error is not None:
            raise self.admin_factory_error
        return self.settings_admin

    def reader(self) -> FakeLogReading:
        """Build the log reader."""
        return self.log_reading

    def storage(self) -> FakeStorageReading:
        """Build the storage reader."""
        return self.storage_reading

    def removal(self, older_than_s: float | None) -> FakeStorageRemoval:
        """Build the remover of what is due; remember the age."""
        self.storage_removal.older_than.append(older_than_s)
        return self.storage_removal

    def listing(self) -> RunListingService:
        """Build the run lister; count the call and fail when the test says so."""
        self.listing_factory_calls += 1
        if self.listing_factory_error is not None:
            raise self.listing_factory_error
        return self.run_listing

    def services(self) -> Services:
        """Build the services bundle; count the call and fail when the test says so."""
        self.factory_calls += 1
        if self.factory_error is not None:
            raise self.factory_error
        return Services(
            start=self.start,
            status=self.status,
            stop=self.stop,
            wait=self.wait,
            report=self.report,
            quarantine=self.quarantine,
        )


@dataclass(frozen=True)
class Outcome:
    """Everything one command run produced."""

    code: int
    stdout: str
    stderr: str


def invoke(argv: Sequence[str], book: Book) -> Outcome:
    """Run the command against the fakes of `book`."""
    stdout, stderr = io.StringIO(), io.StringIO()
    code = main(
        argv,
        stdout,
        stderr,
        FixedVersion(),
        book.services,
        book.scope,
        settings_admin=book.admin,
        run_listing=book.listing,
        log_reading=book.reader,
        storage_reading=book.storage,
        storage_removal=book.removal,
        actions=book.actions,
        warnings=ThreadWarnings(),
        attention=NoAttention(),
    )
    assert_listed(argv, code)
    assert_conforms(argv, stdout.getvalue())
    return Outcome(code, stdout.getvalue(), stderr.getvalue())
