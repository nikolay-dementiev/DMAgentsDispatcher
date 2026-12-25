"""Composition root of the agentsd command: the only place that builds concrete objects."""

import sys
import time
from collections.abc import Mapping
from functools import partial

from agents_dispatcher.adapters.system.account_settings import AccountSettings
from agents_dispatcher.adapters.system.boot_identity import SystemBootIdentity
from agents_dispatcher.adapters.system.claude_provider import ClaudeCodeProvider
from agents_dispatcher.adapters.system.claude_worker import DEFAULT_PATH
from agents_dispatcher.adapters.system.codex_provider import CodexProvider
from agents_dispatcher.adapters.system.decision_log import (
    FileCleanupObserver,
    FileDecisionLog,
    FileQuarantineLog,
    FileResidualLog,
)
from agents_dispatcher.adapters.system.detached_launcher import DetachedSupervisorLauncher
from agents_dispatcher.adapters.system.git_workspace import GitWorkspace
from agents_dispatcher.adapters.system.json_report import JsonReportAmender, JsonReportRenderer
from agents_dispatcher.adapters.system.kept_sandbox import KeptSandbox
from agents_dispatcher.adapters.system.orphan_sweep import OrphanSweeper
from agents_dispatcher.adapters.system.os_free_space import OsFreeSpace
from agents_dispatcher.adapters.system.os_signaller import OsSignaller
from agents_dispatcher.adapters.system.package_version import PackageMetadataVersionSource
from agents_dispatcher.adapters.system.process_census import LibprocCensus
from agents_dispatcher.adapters.system.process_table import LibprocProcessTable
from agents_dispatcher.adapters.system.quarantine_look import QuarantineLook
from agents_dispatcher.adapters.system.run_folder_remover import DiskFolderRemover
from agents_dispatcher.adapters.system.run_log_reader import RunLogProcessReader
from agents_dispatcher.adapters.system.run_owner_lock import FileRunOwners
from agents_dispatcher.adapters.system.settings_loader import (
    account_home_dir,
    account_user_name,
    user_settings_path,
)
from agents_dispatcher.adapters.system.signal_interrupts import SignalInterrupts
from agents_dispatcher.adapters.system.sqlite_held_runs import SqliteHeldRuns
from agents_dispatcher.adapters.system.sqlite_run_lister import SqliteRunLister
from agents_dispatcher.adapters.system.sqlite_run_store import write_warning
from agents_dispatcher.adapters.system.storage_inventory import DiskStorageInventory, Places
from agents_dispatcher.adapters.system.system_clock import (
    MonotonicAwakeClock,
    SuspendInclusiveClock,
)
from agents_dispatcher.adapters.system.system_sleeper import SystemSleeper
from agents_dispatcher.adapters.system.thread_warnings import ThreadWarnings
from agents_dispatcher.adapters.system.timestamps import iso_utc
from agents_dispatcher.adapters.system.uuid_ids import UuidRunIds
from agents_dispatcher.adapters.system.work_log import work_log_for
from agents_dispatcher.adapters.system.work_log_maintenance import FileActionLog
from agents_dispatcher.application.attention import AttentionReader, HeldRuns, ReadAttention
from agents_dispatcher.application.call_warnings import (
    LOG_LINE_LOST,
    STORE_LEFTOVER,
    SWEEP_PROBLEM,
    WarningSink,
    told_and_kept,
)
from agents_dispatcher.application.containment import ContainmentCleanup
from agents_dispatcher.application.log_read import LogReading
from agents_dispatcher.application.quarantine_resolution import (
    QUARANTINE_FOLLOW_UP,
    ResolveQuarantine,
    SweepAndRecheck,
)
from agents_dispatcher.application.routing import Router, TaskResolver
from agents_dispatcher.application.run_listing import ListRuns, RunListingService
from agents_dispatcher.application.run_queries import ReadReport, RunStatus, StopRun, WaitRun
from agents_dispatcher.application.services import Services
from agents_dispatcher.application.settings import Settings
from agents_dispatcher.application.start_run import StartRun
from agents_dispatcher.application.storage_admission import StorageAdmission
from agents_dispatcher.application.storage_removal import ApplyStorage
from agents_dispatcher.application.storage_report import ReadStorage, shortened
from agents_dispatcher.composition.account_store import open_account_store
from agents_dispatcher.composition.log_reading import build_log_reading
from agents_dispatcher.composition.mcp import serve_account
from agents_dispatcher.composition.processes import build_process_starter
from agents_dispatcher.composition.retention import apply_account_retention, storage_policy
from agents_dispatcher.composition.wiring import (
    CONTROL_DIR,
    STORE_FILE,
    WorkerEnvironment,
    build_account_gates,
    launcher_config,
    live_run_identities,
    load_account_settings,
)
from agents_dispatcher.domain.run import Limits, RunId
from agents_dispatcher.interfaces.cli.app import main as run_cli

# A run is abandoned this long after the start-up bound: time for a slow `start` to answer.
UNCLAIMED_MARGIN_S = 5.0


def main() -> int:
    """Entry point of the console script."""
    warnings = ThreadWarnings()
    services = partial(build_account_services, warnings)
    attention = build_account_attention()
    return run_cli(
        sys.argv[1:],
        sys.stdout,
        sys.stderr,
        PackageMetadataVersionSource(),
        services,
        SignalInterrupts(),
        serve_mcp=lambda: serve_account(services, warnings=warnings, attention=attention_over),
        settings_admin=lambda: AccountSettings(account_home_dir()),
        run_listing=build_account_run_listing,
        log_reading=build_account_log_reading,
        storage_reading=build_account_storage_reading,
        storage_removal=build_account_storage_removal,
        actions=AccountActionLog(),
        warnings=warnings,
        attention=attention,
    )


class AccountActionLog:
    """Records the commands of the real account and keeps its log folder within the retention.

    The settings are read only when a command has run, so help and usage errors touch nothing. The
    retention pass runs when a run is started, the one command that makes the log grow for a long
    time, and says in the log what it removed.
    """

    def record(self, action: str, data: Mapping[str, object]) -> None:
        """Write the action; a start also applies the retention."""
        settings = load_account_settings(account_home_dir())
        log = work_log_for(settings, caller="cli")
        FileActionLog(log).record(action, data)
        if str(data.get("command")) in {"start", "run"}:
            apply_account_retention(settings, log)


def build_account_services(warnings: WarningSink) -> Services:
    """Load the settings of the real account and wire the services; called only for a command."""
    account_home = account_home_dir()
    return build_services(
        load_account_settings(account_home),
        account_home=account_home,
        account_user=account_user_name(),
        interpreter=sys.executable,
        path=DEFAULT_PATH,
        user_settings=user_settings_path(account_home),
        warnings=warnings,
    )


def _held_under(settings: Settings) -> tuple[HeldRuns, int]:
    """Return the held runs of the store of `settings`, and how many a reply lists."""
    runs = SqliteHeldRuns(
        f"{settings.store_path}/{STORE_FILE}", busy_s=settings.public_attention_busy_s
    )
    return runs, settings.public_attention_max_items


def build_account_attention() -> AttentionReader:
    """Build the reader of what waits for a person; it loads the settings at each reading."""
    return ReadAttention(lambda: _held_under(load_account_settings(account_home_dir())))


def attention_over(settings: Settings) -> AttentionReader:
    """Build the reader for a process that keeps one set of settings, such as the server."""
    return ReadAttention(lambda: _held_under(settings))


def build_account_log_reading() -> LogReading:
    """Load the settings and build the reader of the work log; it writes and locks nothing."""
    settings = load_account_settings(account_home_dir())
    return build_log_reading(settings, answer_bytes=settings.public_log_answer_bytes)


def build_account_run_listing() -> RunListingService:
    """Load the settings and build the reader that lists runs; it opens no store for writing."""
    settings = load_account_settings(account_home_dir())
    return ListRuns(
        lister=SqliteRunLister(
            f"{settings.store_path}/{STORE_FILE}", busy_s=settings.sqlite_busy_s
        ),
        summary_bytes=settings.public_summary_bytes,
        default_items=settings.public_list_default_items,
        max_items=settings.public_list_max_items,
    )


def _storage_inventory(settings: Settings) -> DiskStorageInventory:
    """Build the look at the three places of the account."""
    places = Places(
        store=f"{settings.store_path}/{STORE_FILE}",
        run_area=settings.run_area_path,
        logs=settings.logging_directory,
        locks=f"{settings.store_path}/{CONTROL_DIR}/locks",
    )
    return DiskStorageInventory(places, busy_s=settings.sqlite_busy_s)


def build_account_storage_reading() -> ReadStorage:
    """Load the settings and build the reader of what is stored; it changes nothing."""
    settings = load_account_settings(account_home_dir())
    return ReadStorage(_storage_inventory(settings), storage_policy(settings), time.time)


def build_account_storage_removal(older_than_s: float | None) -> ApplyStorage:
    """Load the settings and build what removes the folders that are due."""
    settings = load_account_settings(account_home_dir())
    work_log = work_log_for(settings, caller="cli")

    def repo_of(run_id: RunId) -> str:
        return open_account_store(settings).get(run_id).repo

    remover = DiskFolderRemover(
        settings.run_area_path,
        build_process_starter(settings, work_log),
        repo_of,
        FileRunOwners(f"{settings.store_path}/{CONTROL_DIR}"),
    )
    policy = storage_policy(settings)
    if older_than_s is not None:
        policy = shortened(policy, older_than_s)
    return ApplyStorage(_storage_inventory(settings), remover, policy, time.time)


def build_services(  # noqa: PLR0913 - one keyword per fact about the account and the interpreter
    settings: Settings,
    *,
    account_home: str,
    account_user: str,
    interpreter: str,
    path: str,
    user_settings: str,
    warnings: WarningSink,
) -> Services:
    """Wire the use cases of the commands; the router refuses what the supervisor could not run."""
    work_log = work_log_for(settings, caller="cli")
    starter = build_process_starter(settings, work_log)
    store = open_account_store(
        settings, warn=told_and_kept(warnings, STORE_LEFTOVER, write_warning)
    )
    owners = FileRunOwners(f"{settings.store_path}/{CONTROL_DIR}")
    clock = SuspendInclusiveClock()
    sleeper = SystemSleeper()
    environment = WorkerEnvironment(account_home, account_user, interpreter, path)
    status = RunStatus(reader=store, owner=owners, summary_bytes=settings.public_summary_bytes)
    table = LibprocProcessTable()
    cleanup = ContainmentCleanup(
        LibprocCensus(table),
        OsSignaller(table),
        sleeper,
        settings.observation,
        FileCleanupObserver(work_log),
    ).run
    protected = live_run_identities(store)
    logged = RunLogProcessReader(settings.logging_directory)
    boot = SystemBootIdentity(sys.platform)
    closer = OrphanSweeper(
        store,
        table,
        owners,
        term_grace_s=settings.term_grace_s,
        kill_wait_s=settings.kill_wait_s,
        unclaimed_after_s=settings.watchdog_startup_s + UNCLAIMED_MARGIN_S,
        run_area=settings.run_area_path,
        containment=cleanup,
        protected=protected,
        notify=told_and_kept(warnings, SWEEP_PROBLEM, write_warning),
        residuals=FileResidualLog(work_log),
        fail_closed=settings.logging_failure_policy == "fail_closed",
        logged=logged,
        boot=boot,
    )
    quarantine = ResolveQuarantine(
        ledger=store,
        look=QuarantineLook(
            store,
            table,
            run_area=settings.run_area_path,
            containment=cleanup,
            protected=protected,
            logged=logged,
            boot=boot,
        ),
        workspace=KeptSandbox(settings.run_area_path, starter),
        amender=JsonReportAmender(),
        events=FileQuarantineLog(work_log),
        epoch_s=time.time,
        warn=told_and_kept(warnings, LOG_LINE_LOST, write_warning),
        follow_up=told_and_kept(warnings, QUARANTINE_FOLLOW_UP, write_warning),
        stamp=iso_utc,
    )
    return Services(
        start=StartRun(
            repository=GitWorkspace(settings.run_area_path, starter),
            ids=UuidRunIds(),
            store=store,
            sweeper=SweepAndRecheck(closer, quarantine),
            launcher=DetachedSupervisorLauncher(
                launcher_config(settings, environment, user_settings=user_settings), starter
            ),
            awake=MonotonicAwakeClock(),
            sleeper=sleeper,
            renderer=JsonReportRenderer(),
            default_limits=Limits(hard_s=settings.hard_s, memory_bytes=settings.memory_bytes),
            startup_s=settings.watchdog_startup_s,
            scan_s=settings.watchdog_scan_s,
            summary_bytes=settings.public_summary_bytes,
            input_bytes=settings.input_bytes,
            resolver=TaskResolver(
                settings.tasks,
                default_mode=settings.default_mode,
                default_chain=settings.default_chain,
                allow_write_tasks=settings.allow_write_tasks,
            ),
            capacities={name: item.capacity for name, item in settings.providers.items()},
            warnings=warnings,
            storage=StorageAdmission(
                OsFreeSpace(), settings.run_area_path, settings.free_floor_bytes
            ),
            router=Router(
                {
                    "builtin.claude": ClaudeCodeProvider(settings.executables["anthropic"], path),
                    "builtin.codex": CodexProvider(settings.executables["openai"], path),
                },
                settings.providers,
                occupancy=store,
                gates=build_account_gates(
                    settings,
                    environment,
                    store=store,
                    table=LibprocProcessTable(),
                    work_log=work_log,
                    starter=starter,
                ),
                recommendation_model=settings.recommendation_model,
                recommendation_effort=settings.recommendation_effort,
            ),
            decisions=FileDecisionLog(work_log),
        ),
        status=status,
        stop=StopRun(stops=store, reason_bytes=settings.public_reason_bytes),
        wait=WaitRun(
            status=status,
            closer=closer,
            clock=clock,
            sleeper=sleeper,
            scan_s=settings.watchdog_scan_s,
        ),
        report=ReadReport(status=status),
        quarantine=quarantine,
    )
