"""The agentsd command line: parsing, dispatch and presentation."""

import argparse
import json
import re
import sys
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, NoReturn, TextIO

from agents_dispatcher.application import reply
from agents_dispatcher.application.attention import AttentionReader
from agents_dispatcher.application.call_warnings import CallWarnings
from agents_dispatcher.application.errors import (
    NoProviderEligibleError,
    ReportUnavailableError,
    RunStoreError,
    StartFailedAfterAcceptError,
    StartInterruptedError,
)
from agents_dispatcher.application.failures import Failure, FailureKind, describe
from agents_dispatcher.application.log_read import (
    LogQueryError,
    LogReadingFactory,
    LogUnreadableError,
    parse_instant,
)
from agents_dispatcher.application.public_views import (
    config_init_answer,
    config_show_answer,
    followed_answer,
    list_answer,
    log_answer,
    quarantine_answer,
    recommendation_answer,
    rejection_payload,
    report_answer,
    started_answer,
    status_answer,
    stop_answer,
    storage_answer,
    wait_answer,
)
from agents_dispatcher.application.quarantine_resolution import STILL_HELD
from agents_dispatcher.application.reply import Answer, RejectedError, Success
from agents_dispatcher.application.run_listing import ListLimitError, RunListingFactory
from agents_dispatcher.application.run_queries import ReportResult, WaitResult
from agents_dispatcher.application.services import ServiceFactory, Services
from agents_dispatcher.application.settings import SettingsError
from agents_dispatcher.application.settings_admin import SettingsAdminFactory
from agents_dispatcher.application.storage_removal import StorageRemovalFactory
from agents_dispatcher.application.storage_report import StorageReadingFactory
from agents_dispatcher.domain.routing import Recommendation
from agents_dispatcher.domain.run import (
    LIMIT_HIT_MEMBER,
    LIMITS_MEMBER,
    RESULT_TEXT_MEMBER,
    RunId,
    RunState,
    TaskSpec,
    TerminalReason,
    validate_caller_ref,
)
from agents_dispatcher.domain.views import RunSummary, escape_controls
from agents_dispatcher.interfaces.cli.catalogue import CATALOGUE, render_help, render_root_help
from agents_dispatcher.interfaces.cli.exit_codes import (
    EXIT_BY_KIND,
    EXIT_BY_REASON,
    EXIT_FAILURE,
    EXIT_OK,
    EXIT_PENDING,
    EXIT_REJECTED,
)
from agents_dispatcher.interfaces.cli.failure_codes import (
    INTERRUPTED,
    MCP_UNAVAILABLE,
    VERSION_UNKNOWN,
    no_stored_report,
    refusal,
)
from agents_dispatcher.interfaces.cli.failure_output import write_failure
from agents_dispatcher.interfaces.cli.output import FORMATS, JSON, TEXT, Output
from agents_dispatcher.interfaces.cli.services import (
    ActionLog,
    InterruptFlag,
    InterruptScope,
    VersionSource,
)

PROGRAM = "agentsd"
_HELP_HELP = "show this help and exit"
_RUN_ID_HELP = "the run id that `start` printed"

MESSAGE_RESULT_CHARS = 300
# `run` waits in slices so a signal is noticed within about a second.
WAIT_SLICE_S = 1.0
INTERRUPT_REASON = "interrupted"
SECOND_INTERRUPT = 2


class _InvalidInputError(Exception):
    """The arguments cannot be understood; `usage` is the usage line of the command that failed."""

    def __init__(self, message: str, usage: str) -> None:
        """Keep the message and the usage line that goes before it."""
        super().__init__(message)
        self.usage = usage


class _HelpRequested(Exception):  # noqa: N818 - a request, not an error
    """A `-h` or `--help` was met; `parser` is the command it belongs to."""

    def __init__(self, parser: argparse.ArgumentParser) -> None:
        """Remember which command's help was asked for."""
        super().__init__("help requested")
        self.parser = parser


class _HelpAction(argparse.Action):
    """Ask for the help of the parser that owns the flag, without exiting."""

    def __init__(self, option_strings: Sequence[str], dest: str) -> None:
        """Take no value; the flag is the whole request."""
        super().__init__(option_strings, dest, nargs=0, default=argparse.SUPPRESS, help=_HELP_HELP)

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,  # noqa: ARG002 - the signature argparse calls
        values: object,  # noqa: ARG002
        option_string: str | None = None,  # noqa: ARG002
    ) -> NoReturn:
        """Raise the request; `main` prints the help and returns 0."""
        raise _HelpRequested(parser)


class _Parser(argparse.ArgumentParser):
    """An argument parser that reports errors to the caller instead of exiting."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401 - argparse's own signature
        """Build the parser; help is plain text on every interpreter (3.14 colours it otherwise)."""
        if sys.version_info >= (3, 14):
            kwargs.setdefault("color", False)
        super().__init__(*args, **kwargs)

    def error(self, message: str) -> NoReturn:
        raise _InvalidInputError(message, self.format_usage())


def _with_help(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Give a command the flags `-h` and `--help`; they are answered while parsing."""
    parser.add_argument("-h", "--help", action=_HelpAction)
    return parser


def _run_id(text: str) -> RunId:
    """Parse a run id; anything but a canonical UUIDv4 is refused."""
    try:
        return RunId(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _instant(text: str) -> float:
    """Parse an ISO 8601 time with a zone; anything else is refused."""
    try:
        return parse_instant(text)
    except LogQueryError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _positive_seconds(text: str) -> float:
    """Parse a timeout in seconds; it must be a number above zero."""
    try:
        value = float(text)
    except ValueError as error:
        message = f"not a number: {text!r}"
        raise argparse.ArgumentTypeError(message) from error
    if not value > 0:
        message = f"must be above zero, got {text}"
        raise argparse.ArgumentTypeError(message)
    return value


_AGE = re.compile(r"([1-9][0-9]{0,8})([smhd])")
_AGE_UNITS = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


def _age(text: str) -> float:
    """Parse an age as a whole number with s, m, h or d; return seconds."""
    match = _AGE.fullmatch(text)
    if match is None:
        message = f"not an age: {text!r}; write it as 45s, 30m, 36h or 2d"
        raise argparse.ArgumentTypeError(message)
    return int(match[1]) * _AGE_UNITS[match[2]]


def _utc(epoch_s: float) -> str:
    """Return an epoch time as whole seconds in UTC, e.g. 2026-12-02T09:30:00Z."""
    return datetime.fromtimestamp(epoch_s, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _run_state(text: str) -> RunState:
    """Parse a run state by its name; the message lists the names that exist."""
    try:
        return RunState[text]
    except KeyError as error:
        names = ", ".join(state.name for state in RunState)
        message = f"not a run state: {text!r}; use one of {names}"
        raise argparse.ArgumentTypeError(message) from error


def _caller_ref(text: str) -> str:
    """Parse a caller reference; a filter that no run could match is refused."""
    try:
        return validate_caller_ref(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _add_format(command: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Give a command `--format json|text` and `--json`; the last one given wins."""
    command.add_argument(
        "--format",
        choices=FORMATS,
        default=JSON,
        help="how the answer is shown: json (the default, for programs) or text (for a person, "
        "not a parsing contract); when several are given, the last one wins",
    )
    command.add_argument(
        "--json", dest="format", action="store_const", const=JSON, help="same as --format json"
    )
    return command


def _add_task_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument("--repo", required=True, help="path inside a local Git working tree")
    command.add_argument("--task", required=True, help="the task text; sent on standard input")
    command.add_argument(
        "--task-type",
        help="the kind of task: sets its mode (read or write) and the providers tried, in order",
    )
    command.add_argument(
        "--provider", help="use only this provider of the task's chain, with no fallback"
    )
    command.add_argument(
        "--caller-ref",
        help="your own reference for the run, up to 128 ASCII characters; shown by status and list",
    )
    command.add_argument("--hard-s", type=float, help="override the hard time limit, in seconds")
    command.add_argument("--memory-bytes", type=int, help="override the memory limit, in bytes")


def _add_gc_arguments(cleanup: argparse.ArgumentParser) -> None:
    """Add the flags that turn the preview of `gc` into a removal."""
    cleanup.add_argument("--apply", action="store_true", help="remove what the preview lists")
    cleanup.add_argument(
        "--older-than", type=_age, help="for this call only, how old is old enough, as 2d or 36h"
    )
    cleanup.add_argument("--confirm", action="store_true", help="needed together with --older-than")


def build_parser() -> argparse.ArgumentParser:
    """Build the parser of `agentsd` with every command, its help and its exit codes."""
    parser = _Parser(
        prog=PROGRAM,
        description=_description(()),
        epilog=render_root_help(CATALOGUE[()]),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        add_help=False,
        allow_abbrev=False,
    )
    parser.add_argument("-h", "--help", action="store_true", help=_HELP_HELP)
    parser.add_argument("--version", action="store_true", help="print the version and exit")
    commands = parser.add_subparsers(dest="command", metavar="command")
    _add_task_arguments(_add_format(_command(commands, ("start",))))
    _add_task_arguments(_add_format(_command(commands, ("run",))))
    status = _add_format(_command(commands, ("status",)))
    status.add_argument("run_id", type=_run_id, help=_RUN_ID_HELP)
    wait = _add_format(_command(commands, ("wait",)))
    wait.add_argument("run_id", type=_run_id, help=_RUN_ID_HELP)
    wait.add_argument("--timeout-s", type=_positive_seconds, help="give up waiting after this long")
    stop = _add_format(_command(commands, ("stop",)))
    stop.add_argument("run_id", type=_run_id, help=_RUN_ID_HELP)
    stop.add_argument("--reason", required=True, help="why the run is stopped")
    report = _add_format(_command(commands, ("report",)))
    report.add_argument("run_id", type=_run_id, help=_RUN_ID_HELP)
    listing = _add_format(_command(commands, ("list",)))
    listing.add_argument("--state", type=_run_state, help="only runs in this state")
    listing.add_argument("--provider", help="only runs on this provider")
    listing.add_argument("--task", help="only runs of this task type")
    listing.add_argument(
        "--caller-ref", type=_caller_ref, help="only runs with exactly this reference"
    )
    listing.add_argument("--limit", type=int, help="show at most this many runs")
    _add_format(_command(commands, ("storage",)))
    _add_gc_arguments(_add_format(_command(commands, ("gc",))))
    log = _add_format(_command(commands, ("log",)))
    log.add_argument("--run", dest="run_id", type=_run_id, help="read the log of this run only")
    log.add_argument("--since", type=_instant, help="only records at or after this time")
    log.add_argument("--until", type=_instant, help="only records before this time")
    log.add_argument("--component", help="only records of this component")
    log.add_argument("--limit", type=int, help="show at most this many records")
    quarantine = _command(commands, ("quarantine",))
    quarantine_commands = quarantine.add_subparsers(dest="quarantine_command", metavar="resolve")
    resolve = _add_format(_command(quarantine_commands, ("quarantine", "resolve")))
    resolve.add_argument("run_id", type=_run_id, help=_RUN_ID_HELP)
    resolve.add_argument(
        "--release",
        action="store_true",
        help="accept the risk of leftover processes and end the run (needs --confirm)",
    )
    resolve.add_argument("--confirm", help="repeat the run id to confirm a release")
    help_command = _command(commands, ("help",))
    help_command.add_argument(
        "topic", nargs="*", metavar="COMMAND", help="the command to show, for example: quarantine"
    )
    config = _command(commands, ("config",))
    config_commands = config.add_subparsers(dest="config_command", metavar="init|show")
    _add_format(_command(config_commands, ("config", "init")))
    show = _add_format(_command(config_commands, ("config", "show")))
    show.add_argument(
        "--effective", action="store_true", help="show every setting, not only the file's own"
    )
    show.add_argument(
        "--explain", action="store_true", help="name the source of each value: default or user"
    )
    mcp = _command(commands, ("mcp",))
    mcp_commands = mcp.add_subparsers(dest="mcp_command", metavar="serve")
    _command(mcp_commands, ("mcp", "serve"))
    return parser


def _description(path: tuple[str, ...]) -> str:
    """Return the help text of a command: what the catalogue says about it."""
    entry = CATALOGUE[path]
    return entry.description if not path else render_help(entry)


def _command(actions: Any, path: tuple[str, ...]) -> argparse.ArgumentParser:  # noqa: ANN401
    """Add the parser of one command, with its summary and help from the catalogue."""
    entry = CATALOGUE[path]
    return _with_help(
        actions.add_parser(
            path[-1],
            help=entry.summary,
            description=_description(path),
            formatter_class=argparse.RawDescriptionHelpFormatter,
            add_help=False,
            allow_abbrev=False,
        )
    )


def command_parsers(
    root: argparse.ArgumentParser,
) -> dict[tuple[str, ...], argparse.ArgumentParser]:
    """Return every parser of the tree by its command path; the root has the empty path."""
    found: dict[tuple[str, ...], argparse.ArgumentParser] = {(): root}

    def walk(parser: argparse.ArgumentParser, path: tuple[str, ...]) -> None:
        for action in parser._actions:  # noqa: SLF001 - argparse has no public listing
            if isinstance(action, argparse._SubParsersAction):  # noqa: SLF001
                for name, child in action.choices.items():
                    found[(*path, name)] = child
                    walk(child, (*path, name))

    walk(root, ())
    return found


def _parse(
    parser: argparse.ArgumentParser, argv: Sequence[str], stdout: TextIO, stderr: TextIO
) -> argparse.Namespace | int:
    """Parse the arguments; a help request or a usage error is answered as an exit code."""
    try:
        arguments, extras = parser.parse_known_args(argv)
    except _HelpRequested as request:
        stdout.write(request.parser.format_help())
        return EXIT_OK
    except _InvalidInputError as error:
        output = Output(stdout, operation=_recognised(parser, argv), warnings=None, attention=None)
        return _refuse(output, stderr, refusal(str(error)), usage=error.usage)
    if extras:
        message = f"unrecognized arguments: {' '.join(extras)}"
        output = Output(
            stdout,
            text=getattr(arguments, "format", JSON) == TEXT,
            operation=_operation(arguments) or _recognised(parser, argv),
            warnings=None,
            attention=None,
        )
        return _refuse(output, stderr, refusal(message), usage=_usage_of(parser, arguments))
    return arguments


def _refuse(stdout: Output, stderr: TextIO, failure: Failure, *, usage: str = "") -> int:
    """Print a failure: the object on stdout, `agentsd: error: <text>` on stderr, usage first."""
    text = f"{usage}{PROGRAM}: error: {escape_controls(failure.text)}\n"
    return write_failure(stdout, stderr, failure, text)


def _help(
    arguments: argparse.Namespace, parser: argparse.ArgumentParser, stdout: TextIO, stderr: TextIO
) -> int:
    """Print the help of the command the topic names: what `--help` of that command prints."""
    path = tuple(arguments.topic)
    parsers = command_parsers(parser)
    if path not in parsers:
        message = f"unknown command to show help for: {' '.join(path)}"
        return _refuse(
            Output(stdout, operation="help", warnings=None, attention=None),
            stderr,
            refusal(message),
            usage=parsers[("help",)].format_usage(),
        )
    stdout.write(parsers[path].format_help())
    return EXIT_OK


def _usage_of(root: argparse.ArgumentParser, arguments: argparse.Namespace) -> str:
    """Return the usage line of the command the arguments name; the root's when none."""
    names = (
        getattr(arguments, "command", None),
        getattr(arguments, "quarantine_command", None),
        getattr(arguments, "mcp_command", None),
        getattr(arguments, "config_command", None),
    )
    path = tuple(name for name in names if name)
    return command_parsers(root)[path].format_usage()


def main(  # noqa: PLR0913, PLR0917 - the entry point receives every collaborator the commands need
    argv: Sequence[str],
    stdout: TextIO,
    stderr: TextIO,
    version_source: VersionSource,
    services: ServiceFactory,
    interrupts: InterruptScope,
    *,
    serve_mcp: Callable[[], int] | None = None,
    settings_admin: SettingsAdminFactory | None = None,
    run_listing: RunListingFactory | None = None,
    log_reading: LogReadingFactory | None = None,
    storage_reading: StorageReadingFactory | None = None,
    storage_removal: StorageRemovalFactory | None = None,
    actions: ActionLog | None = None,
    warnings: CallWarnings,
    attention: AttentionReader,
) -> int:
    """Run the command and return the process exit code.

    `services` is called only for a command that needs it, so help, version and usage errors
    work with broken settings.
    """
    parser = build_parser()
    parsed = _parse(parser, argv, stdout, stderr)
    if isinstance(parsed, int):
        return parsed
    arguments = parsed
    warnings.begin()
    early = _answer_without_a_command(arguments, parser, version_source, stdout, stderr)
    if early is not None:
        return early
    code = _run_command(
        arguments,
        parser,
        Output(
            stdout,
            text=getattr(arguments, "format", JSON) == TEXT,
            operation=_operation(arguments),
            warnings=warnings,
            attention=attention,
        ),
        stdout,
        stderr,
        services,
        interrupts,
        serve_mcp=serve_mcp,
        settings_admin=settings_admin,
        run_listing=run_listing,
        log_reading=log_reading,
        storage_reading=storage_reading,
        storage_removal=storage_removal,
    )
    _record_action(actions, arguments, code, stderr)
    return code


def _operation(arguments: argparse.Namespace) -> str | None:
    """Return the operation the arguments ask for: what a reply names it, on every front end."""
    command: str | None = arguments.command
    if command == "start":
        return "start" if arguments.provider else "route"
    if command in {"config", "quarantine", "mcp"}:
        sub = getattr(arguments, f"{command}_command", None)
        return f"{command}.{sub}" if sub else command
    return command


def _recognised(parser: argparse.ArgumentParser, argv: Sequence[str]) -> str | None:
    """Return the command a refused line names, when its words are a command; else None."""
    words = [word for word in argv if not word.startswith("-")]
    commands = command_parsers(parser)
    for length in (2, 1):
        path = tuple(words[:length])
        if len(path) == length and path in commands:
            return ".".join(path)
    return None


def _command_name(arguments: argparse.Namespace) -> str:
    """Return the command with its subcommand, as a person typed it."""
    parts = [arguments.command]
    for sub in ("config_command", "quarantine_command", "mcp_command"):
        value = getattr(arguments, sub, None)
        if value:
            parts.append(value)
    return " ".join(parts)


def _record_action(
    actions: ActionLog | None, arguments: argparse.Namespace, code: int, stderr: TextIO
) -> None:
    """Record that the command ran; a record that is lost is told, and the answer stands."""
    if actions is None:
        return
    data: dict[str, object] = {"command": _command_name(arguments), "exit_code": code}
    run_id = getattr(arguments, "run_id", None)
    if run_id is not None:
        data["run_id"] = run_id.value
    try:
        actions.record("cli.command", data)
    except Exception as error:  # noqa: BLE001 - the answer stands; whatever failed is told
        stderr.write(f"agentsd: warning: the work log could not be updated: {error}\n")


def _run_command(  # noqa: PLR0913, PLR0917 - one value per thing the commands need
    arguments: argparse.Namespace,
    parser: argparse.ArgumentParser,
    out: Output,
    stdout: TextIO,
    stderr: TextIO,
    services: ServiceFactory,
    interrupts: InterruptScope,
    *,
    serve_mcp: Callable[[], int] | None,
    settings_admin: SettingsAdminFactory | None,
    run_listing: RunListingFactory | None,
    log_reading: LogReadingFactory | None,
    storage_reading: StorageReadingFactory | None,
    storage_removal: StorageRemovalFactory | None,
) -> int:
    """Run the parsed command and return its exit code."""
    without_services = {
        "mcp": lambda: _mcp(arguments, _usage_of(parser, arguments), serve_mcp, stdout, stderr),
        "config": lambda: _config(
            arguments, _usage_of(parser, arguments), settings_admin, out, stderr
        ),
        "list": lambda: _list(arguments, run_listing, out, stderr),
        "log": lambda: _log(arguments, log_reading, out, stderr),
        "storage": lambda: _storage(storage_reading, out, stderr, preview=False),
        "gc": lambda: _gc(
            arguments, _usage_of(parser, arguments), storage_reading, storage_removal, out, stderr
        ),
    }
    if arguments.command in without_services:
        return without_services[arguments.command]()
    if arguments.command == "quarantine":
        refused = _quarantine_refusal(arguments)
        if refused is not None:
            usage = _usage_of(parser, arguments) if refused.show_usage else ""
            return _refuse(out, stderr, refused.failure, usage=usage)
    spec = None
    if arguments.command in {"start", "run"}:
        try:
            spec = TaskSpec(
                repo=arguments.repo,
                task=arguments.task,
                hard_s=arguments.hard_s,
                memory_bytes=arguments.memory_bytes,
                task_type=arguments.task_type,
                provider=arguments.provider,
                caller_ref=arguments.caller_ref,
            )
        except ValueError as error:
            return _refuse(out, stderr, refusal(str(error)))
    return _guarded(
        lambda: _dispatch(
            arguments, spec, services(), interrupts=interrupts, stdout=out, stderr=stderr
        ),
        stderr,
        out,
    )


@dataclass(frozen=True, slots=True)
class _Refused:
    """A `quarantine` command that cannot run: the failure and whether its usage line goes first."""

    failure: Failure
    show_usage: bool


def _quarantine_refusal(arguments: argparse.Namespace) -> _Refused | None:
    """Return why a `quarantine` command cannot run, or None."""
    if arguments.quarantine_command != "resolve":
        return _Refused(refusal("quarantine needs a subcommand: resolve"), show_usage=True)
    if arguments.release and arguments.confirm is None:
        message = "--release needs --confirm with the run id repeated"
        return _Refused(refusal(message), show_usage=False)
    if arguments.confirm is not None and not arguments.release:
        message = "--confirm is only meaningful together with --release"
        return _Refused(refusal(message), show_usage=False)
    return None


def _config(
    arguments: argparse.Namespace,
    usage: str,
    settings_admin: SettingsAdminFactory | None,
    stdout: Output,
    stderr: TextIO,
) -> int:
    """Show the account's settings; no run services are built, so a broken store cannot stop it."""
    if arguments.config_command not in {"init", "show"}:
        message = "config needs a subcommand: init or show"
        return _refuse(stdout, stderr, refusal(message), usage=usage)

    def run() -> int:
        if settings_admin is None:
            message = "settings: the settings commands are not available in this build"
            raise SettingsError(message)
        admin = settings_admin()
        if arguments.config_command == "init":
            stdout.emit(Success(config_init_answer(admin.init())))
        else:
            view = admin.show(effective=arguments.effective)
            stdout.emit(Success(config_show_answer(view, explain=arguments.explain)))
        return EXIT_OK

    return _guarded(run, stderr, stdout)


def _list(
    arguments: argparse.Namespace,
    run_listing: RunListingFactory | None,
    stdout: Output,
    stderr: TextIO,
) -> int:
    """List the stored runs; no run services are built, so a broken store cannot hide the cause."""

    def run() -> int:
        if run_listing is None:
            message = "run store: listing is not available in this build"
            raise RunStoreError(message)
        lister = run_listing()
        try:
            listing = lister.recent(
                state=arguments.state,
                provider=arguments.provider,
                task_type=arguments.task,
                caller_ref=arguments.caller_ref,
                limit=arguments.limit,
            )
        except ListLimitError as error:
            return _refuse(stdout, stderr, refusal(str(error)))
        stdout.emit(Success(list_answer(listing, _utc)))
        return EXIT_OK

    return _guarded(run, stderr, stdout)


def _storage(
    storage_reading: StorageReadingFactory | None,
    stdout: Output,
    stderr: TextIO,
    *,
    preview: bool,
) -> int:
    """Show what is stored; like `list` it builds no run services and writes no store."""

    def run() -> int:
        if storage_reading is None:
            message = "run store: the storage report is not available in this build"
            raise RunStoreError(message)
        stdout.emit(Success(storage_answer(storage_reading().report(), _utc, preview=preview)))
        return EXIT_OK

    return _guarded(run, stderr, stdout)


def _gc(  # noqa: PLR0913, PLR0917 - the parsed call, its two factories and the two streams
    arguments: argparse.Namespace,
    usage: str,
    storage_reading: StorageReadingFactory | None,
    storage_removal: StorageRemovalFactory | None,
    stdout: Output,
    stderr: TextIO,
) -> int:
    """Preview what a cleanup would take, or with `--apply` take it."""
    shortened = arguments.older_than is not None
    if shortened != arguments.confirm or (shortened and not arguments.apply):
        message = "--older-than shortens the times only together with --apply and --confirm"
        return _refuse(stdout, stderr, refusal(message), usage=usage)
    if not arguments.apply:
        return _storage(storage_reading, stdout, stderr, preview=True)

    def run() -> int:
        if storage_removal is None:
            message = "run store: the cleanup is not available in this build"
            raise RunStoreError(message)
        report = storage_removal(arguments.older_than).apply()
        answer = storage_answer(report, _utc, preview=None)
        stdout.emit(Success(answer))
        return EXIT_OK if answer.went_well else EXIT_FAILURE

    return _guarded(run, stderr, stdout)


def _log(
    arguments: argparse.Namespace,
    log_reading: LogReadingFactory | None,
    stdout: Output,
    stderr: TextIO,
) -> int:
    """Read the work log; no run services are built, so a broken store cannot hide the log."""

    def run() -> int:
        if log_reading is None:
            message = "work log: reading is not available in this build"
            raise LogUnreadableError(message)
        try:
            result = log_reading().read(
                run_id=arguments.run_id,
                since=arguments.since,
                until=arguments.until,
                component=arguments.component,
                limit=arguments.limit,
            )
        except LogQueryError as error:
            return _refuse(stdout, stderr, refusal(str(error)))
        run_id = None if arguments.run_id is None else arguments.run_id.value
        stdout.emit(Success(log_answer(result, run_id)))
        return EXIT_OK

    return _guarded(run, stderr, stdout)


def _mcp(
    arguments: argparse.Namespace,
    usage: str,
    serve_mcp: Callable[[], int] | None,
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    """Hand over to the MCP server; it builds its own services and reads its settings once."""
    if arguments.mcp_command != "serve":
        return _refuse(
            Output(stdout, operation="mcp", warnings=None, attention=None),
            stderr,
            refusal("mcp needs a subcommand: serve"),
            usage=usage,
        )
    if serve_mcp is None:
        return _refuse(
            Output(stdout, operation="mcp.serve", warnings=None, attention=None),
            stderr,
            MCP_UNAVAILABLE,
        )
    return _guarded(serve_mcp, stderr, None)


def _answer_without_a_command(
    arguments: argparse.Namespace,
    parser: argparse.ArgumentParser,
    version_source: VersionSource,
    stdout: TextIO,
    stderr: TextIO,
) -> int | None:
    """Answer `--help`, `--version` and a missing command; None when a command must run."""
    if arguments.help:
        stdout.write(parser.format_help())
        return EXIT_OK
    if arguments.version:
        version = version_source.installed_version()
        if version is None:
            return _refuse(Output(stdout, warnings=None, attention=None), stderr, VERSION_UNKNOWN)
        stdout.write(f"{PROGRAM} {version}\n")
        return EXIT_OK
    if arguments.command == "help":
        return _help(arguments, parser, stdout, stderr)
    if arguments.command is None:
        failure = refusal("nothing to do; try --help")
        return _refuse(
            Output(stdout, warnings=None, attention=None),
            stderr,
            failure,
            usage=parser.format_usage(),
        )
    return None


def _guarded(action: Callable[[], int], stderr: TextIO, stdout: Output | None) -> int:
    """Run a command and turn every failure into a message and an exit code.

    `stdout` is None for `mcp serve`: once the server runs, standard output belongs to the
    protocol, so a failure is told on stderr only.
    """
    try:
        return action()
    except KeyboardInterrupt:
        text = f"{PROGRAM}: {INTERRUPTED.text}\n"
        return _fail(stdout, stderr, INTERRUPTED, text)
    except Exception as error:  # noqa: BLE001 - last boundary: name the failure, never a bare trace
        failure = describe(error)
        return _fail(
            stdout, stderr, failure, f"{PROGRAM}: error: {escape_controls(failure.text)}\n"
        )


def _fail(stdout: Output | None, stderr: TextIO, failure: Failure, stderr_text: str) -> int:
    """Tell a failure on stdout (when it is ours) and on stderr; return its exit code."""
    if stdout is None:
        stderr.write(stderr_text)
        return EXIT_BY_KIND[failure.kind]
    return write_failure(stdout, stderr, failure, stderr_text)


def _dispatch(  # noqa: PLR0913 - one value per thing the commands need
    arguments: argparse.Namespace,
    spec: TaskSpec | None,
    services: Services,
    *,
    interrupts: InterruptScope,
    stdout: Output,
    stderr: TextIO,
) -> int:
    """Call the use case of the parsed command and present its answer."""
    command = arguments.command
    if spec is not None:
        return (
            _start(services, spec, stdout, stderr)
            if command == "start"
            else _run(services, spec, interrupts, stdout, stderr)
        )
    if command == "status":
        stdout.emit(Success(status_answer(services.status.status(arguments.run_id))))
        return EXIT_OK
    if command == "quarantine":
        return _quarantine(services, arguments, stdout, stderr)
    if command == "stop":
        return _stop(services, arguments, stdout, stderr)
    if command == "wait":
        return _wait(services, arguments, interrupts, stdout, stderr)
    return _report(services, arguments.run_id, stdout)


def _quarantine(
    services: Services, arguments: argparse.Namespace, stdout: Output, stderr: TextIO
) -> int:
    """Re-check or release a held run; a run that stays held is pending, not failed."""
    if arguments.release:
        resolution = services.quarantine.release(arguments.run_id, confirm=arguments.confirm)
    else:
        resolution = services.quarantine.resolve(arguments.run_id)
    stdout.emit(Success(quarantine_answer(resolution)))
    # The reply is out and holds these: a standard error that is gone must not change the answer.
    with suppress(OSError, ValueError):
        stderr.writelines(
            f"{PROGRAM}: warning: {escape_controls(warning.message)}\n"
            for warning in resolution.warnings
        )
    if resolution.outcome in STILL_HELD:
        return EXIT_PENDING
    return EXIT_FAILURE if resolution.warnings else EXIT_OK


def _submit(services: Services, spec: TaskSpec, stdout: Output, stderr: TextIO) -> RunSummary | int:
    """Start the task; anything but a started run is printed and becomes the exit code.

    A recommendation, a rejection and a start that failed after storing its run are answered
    here; a failure that stored nothing goes on to the command boundary.
    """
    try:
        outcome = services.start.start(spec)
    except NoProviderEligibleError as error:
        failure = describe(error)
        try:
            rejection = rejection_payload(error.rejected)
            stdout.emit(reply.Failure(RejectedError(failure.code, failure.text, rejection)))
        finally:  # the reason is told even when the object cannot be printed
            stderr.write(f"{PROGRAM}: error: {failure.text}\n")
        return EXIT_REJECTED
    except StartFailedAfterAcceptError as error:
        return _refuse_start(stdout, stderr, error)
    if isinstance(outcome, Recommendation):
        stdout.emit(Success(recommendation_answer(outcome)))
        return EXIT_OK
    return outcome


def _refuse_start(stdout: Output, stderr: TextIO, error: StartFailedAfterAcceptError) -> int:
    """Print a start that failed after storing its run, with what to do about that run."""
    run_id = error.run_id
    failure = describe(error)
    if failure.kind is FailureKind.ACCEPTED_PENDING:
        line = failure.text  # names the run, `wait` and `stop` already
    elif failure.kind is FailureKind.LAUNCH_LOST:  # the run is ended: nothing is left to stop
        line = _after_failure(run_id, failure, _follow_commands(run_id))
    else:
        run = run_id.value
        stop = f"agentsd stop {run} --reason abandoned"  # the command requires a reason
        then = f"follow it with 'agentsd status {run}' or end it with '{stop}'"
        line = _after_failure(run_id, failure, then)
    return _refuse_run(stdout, stderr, run_id, failure, line)


def _start(services: Services, spec: TaskSpec, stdout: Output, stderr: TextIO) -> int:
    summary = _submit(services, spec, stdout, stderr)
    if isinstance(summary, int):
        return summary
    stdout.emit(Success(started_answer(summary)))
    return EXIT_OK


def _stop(services: Services, arguments: argparse.Namespace, stdout: Output, stderr: TextIO) -> int:
    try:
        receipt = services.stop.stop(arguments.run_id, arguments.reason)
    except ValueError as error:
        return _refuse(stdout, stderr, refusal(str(error)))
    stdout.emit(Success(stop_answer(receipt)))
    return EXIT_OK


def _wait(
    services: Services,
    arguments: argparse.Namespace,
    interrupts: InterruptScope,
    stdout: Output,
    stderr: TextIO,
) -> int:
    """Wait; a signal or the timeout ends the wait and leaves the run alone."""
    with interrupts() as flag:
        result = services.wait.wait(arguments.run_id, arguments.timeout_s, flag.raised)
        interrupted = flag.raised()
    if result.ready:
        return _ready(result, stdout, stderr)
    if interrupted:
        stderr.write(f"{PROGRAM}: wait interrupted; run {arguments.run_id.value} keeps running\n")
    stdout.emit(Success(wait_answer(result)))
    return EXIT_PENDING


def _ready(result: WaitResult, stdout: Output, stderr: TextIO) -> int:
    """Print a finished run and return the exit code of its terminal reason."""
    stdout.emit(Success(wait_answer(result)))
    reason = result.status.run.reason
    if reason is None:
        stderr.write(f"{PROGRAM}: error: run {result.status.run.run_id.value} has no reason\n")
        return EXIT_FAILURE
    return EXIT_BY_REASON[reason]


def _report(services: Services, run_id: RunId, stdout: Output) -> int:
    result = services.report.report(run_id)
    stdout.emit(Success(_stored_report(result)))
    return EXIT_PENDING if result.report_json is None else EXIT_OK


def _stored_report(result: ReportResult) -> Answer:
    """Return the answer of the stored report, or the pending one; refuse damaged text."""
    try:
        return report_answer(result, json.loads)
    except (ValueError, TypeError) as error:
        message = f"the stored report cannot be read: {error}"
        raise ReportUnavailableError(message) from error


def _run(
    services: Services,
    spec: TaskSpec,
    interrupts: InterruptScope,
    stdout: Output,
    stderr: TextIO,
) -> int:
    """Start, wait for the end without a limit, print the stored report.

    Once the start has answered, a failure raised while the run is followed names it, so that the
    caller can follow it. A start that fails is printed as `start` prints it, and names its run
    when it had stored one.
    """
    summary = _submit(services, spec, stdout, stderr)
    if isinstance(summary, int):
        return summary
    run_id = summary.run_id
    interruption = _Interruption(interrupts)
    try:
        return _follow(services, run_id, interruption, stdout, stderr)
    except KeyboardInterrupt:  # outside the interrupt scope: the run is live
        message = f"interrupted while following run {run_id.value}"
        failure = describe(StartInterruptedError(run_id, message))
        line = failure.text  # names the run and how to follow it already
    except Exception as error:  # noqa: BLE001 - whatever failed, the caller must learn the run
        failure = describe(error)
        line = _after_failure(run_id, failure, _follow_hint(run_id, interruption))
    return _refuse_run(stdout, stderr, run_id, failure, line)


@dataclass(slots=True)
class _Interruption:
    """The interrupt of a followed run: its signal scope, its flag and the stop it led to."""

    scope: InterruptScope
    flag: InterruptFlag | None = None
    stop_confirmed: bool = False

    def stop_unmet(self) -> bool:
        """Say whether the user interrupted and no stop request got through."""
        return self.flag is not None and self.flag.raised() and not self.stop_confirmed


def _follow_hint(run_id: RunId, interruption: _Interruption) -> str:
    """Return the commands for a run the caller lost sight of, and may still want to end."""
    stop = f"agentsd stop {run_id.value} --reason interrupted"  # the command requires a reason
    end = f", or end it with '{stop}'" if interruption.stop_unmet() else ""
    return _follow_commands(run_id) + end


def _follow_commands(run_id: RunId) -> str:
    """Return the commands that show a run."""
    run = run_id.value
    return f"follow it with 'agentsd status {run}' or 'agentsd report {run}'"


def _after_failure(run_id: RunId, failure: Failure, then: str) -> str:
    """Return the line of a failure that leaves a run: the run, named once, then what to do."""
    prefix = "" if run_id.value in failure.text else f"run {run_id.value}: "
    return f"{prefix}{failure.text}; {then}"


def _refuse_run(stdout: Output, stderr: TextIO, run_id: RunId, failure: Failure, line: str) -> int:
    """Print a failure of a run that exists: its id beside the error, `line` for a person."""
    text = f"{PROGRAM}: error: {escape_controls(line)}\n"
    return write_failure(stdout, stderr, failure, text, run_id=run_id)


def _follow(
    services: Services,
    run_id: RunId,
    interruption: _Interruption,
    stdout: Output,
    stderr: TextIO,
) -> int:
    """Wait for the started run inside the interrupt scope and print its stored report.

    `interruption` keeps what became of an interrupt, for the caller that reports a failure.
    """
    with interruption.scope() as flag:
        interruption.flag = flag
        while True:
            result = services.wait.wait(run_id, WAIT_SLICE_S)
            if result.ready:
                break
            if result.status.run.state is RunState.QUARANTINED:
                return _held_back(result, stdout, stderr)
            if flag.raised() and not interruption.stop_confirmed:
                services.stop.stop(run_id, INTERRUPT_REASON)  # a failure ends the loop
                interruption.stop_confirmed = True
            if flag.count() >= SECOND_INTERRUPT:
                stderr.write(
                    f"{PROGRAM}: run {run_id.value} keeps stopping in the background; "
                    f"follow it with 'agentsd wait {run_id.value}'\n"
                )
                stdout.emit(Success(wait_answer(result)))
                return EXIT_PENDING
    reason = result.status.run.reason
    stored = services.report.report(run_id)
    if stored.report_json is None or reason is None:
        failure = no_stored_report(run_id)
        line = f"{failure.text}; {_follow_hint(run_id, interruption)}"
        return _refuse_run(stdout, stderr, run_id, failure, line)
    report = dict(_stored_report(stored).payload)
    stdout.emit(Success(followed_answer(report, reason)))
    if reason is not TerminalReason.COMPLETED:
        stderr.write(_not_completed_message(run_id, reason, report))
    return EXIT_BY_REASON[reason]


def _held_back(result: WaitResult, stdout: Output, stderr: TextIO) -> int:
    """Print a run that is quarantined and say how to resolve it; it will not end by itself."""
    stdout.emit(Success(wait_answer(result)))
    run_id = result.status.run.run_id
    stderr.write(
        f"{PROGRAM}: run {run_id.value} is held in quarantine: a worker process could not be "
        f"shown gone; resolve it with 'agentsd quarantine resolve {run_id.value}'\n"
    )
    return EXIT_PENDING


def _not_completed_message(run_id: RunId, reason: TerminalReason, report: dict[str, object]) -> str:
    """Return the one stderr line that says why a run did not complete."""
    limits = report.get(LIMITS_MEMBER)
    hit = limits.get(LIMIT_HIT_MEMBER) if isinstance(limits, dict) else None
    text = report.get(RESULT_TEXT_MEMBER)
    limit = f" (limit hit: {hit})" if hit else ""
    detail = " ".join(text.split())[:MESSAGE_RESULT_CHARS] if isinstance(text, str) else ""
    suffix = f": {detail}" if detail else ""
    return (
        escape_controls(f"{PROGRAM}: run {run_id.value} ended {reason.name}{limit}{suffix}") + "\n"
    )
