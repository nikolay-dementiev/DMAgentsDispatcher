"""What each command says about itself: one entry per command, rendered as help and as docs."""

import json
from dataclasses import dataclass

from agents_dispatcher.interfaces.cli.exit_codes import EXIT_CODES

HELP_POINTER = "Run 'agentsd <command> --help' for the options, the output and the exit codes."
RUN_ID_SAMPLE = "0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
_MEANING = {row.code: row.meaning for row in EXIT_CODES}


@dataclass(frozen=True, slots=True)
class CommandEntry:
    """One command: plain text and facts, free of any argument-parser layout."""

    path: tuple[str, ...]
    summary: str
    description: str
    output: str
    members: tuple[str, ...] | None
    exit_codes: tuple[int, ...]
    example: str
    sample: str | None = None


def exit_code_lines(codes: tuple[int, ...]) -> list[str]:
    """Return one line per code: the number and the table's meaning."""
    return [f"{code:>3}  {_MEANING[code]}" for code in codes]


def render_help(entry: CommandEntry) -> str:
    """Return the text a command's help shows below its usage line."""
    lines = [entry.description, "", f"Output: {entry.output}", "", "Exit codes:"]
    lines += exit_code_lines(entry.exit_codes)
    lines += ["", "Example:", f"  {entry.example}"]
    return "\n".join(lines)


def render_root_help(entry: CommandEntry) -> str:
    """Return the text below the root's description: the whole table and the pointer."""
    lines = ["Exit codes:", *exit_code_lines(tuple(row.code for row in EXIT_CODES))]
    lines += ["", HELP_POINTER, "", "Example:", f"  {entry.example}"]
    return "\n".join(lines)


def _json(value: object) -> str:
    """Return a sample as the pretty-printed JSON a command prints."""
    return json.dumps(value, indent=2)


_RUN = {
    "run_id": RUN_ID_SAMPLE,
    "task": "explain what main() does",
    "task_type": "review",
    "mode": "read",
    "provider": "anthropic",
    "state": "RUNNING",
    "reason": None,
    "branch": None,
    "caller_ref": "ticket-42",
}
_ROUTE = [
    {
        "provider": "anthropic",
        "disposition": "SELECTED",
        "problems": [],
        "model": "claude-sonnet-5-5",
        "effort": "medium",
    }
]
_STATUS = {
    "target": {"run_id": RUN_ID_SAMPLE},
    "revision": 3,
    "run": _RUN,
    "route": _ROUTE,
    "owner_alive": True,
    "stop": None,
}
_REPORT = {
    "run_id": RUN_ID_SAMPLE,
    "state": "TERMINAL",
    "terminal_reason": "COMPLETED",
    "problem": None,
    "task_type": "review",
    "mode": "read",
    "provider": "anthropic",
    "repo": "/work/project",
    "base_commit": "0123456789abcdef0123456789abcdef01234567",
    "branch": None,
    "commits_on_branch": 0,
    "worker": {
        "cli_version": "2.1.304",
        "exit_status": 0,
        "model": "claude-sonnet-5-5",
        "model_source": "reported",
    },
    "route": _ROUTE,
    "duration_s": 12.5,
    "limits": {"configured": {"hard_s": 3600.0, "memory_bytes": 4294967296}, "hit": None},
    "survivors": [],
    "result_text": "main() parses the arguments and starts the loop.",
    "notes": [],
}
_REPORT_MEMBERS = tuple(_REPORT)

_TASK_OUTPUT = (
    "one JSON object with the members run_id and state; when no provider takes the task, a "
    "recommendation object (exit 0) or, on exit 20, an error with the rejection inside it "
    "instead"
)
_REPORT_OUTPUT = (
    "the stored report of the run as one JSON object; for a run that has not ended, "
    'an object with "completion": "PENDING" and the status'
)
_STORAGE = {
    "items": [
        {
            "run_id": RUN_ID_SAMPLE,
            "kind": "folder",
            "path": "/work/state/runs/agentsd-run-" + RUN_ID_SAMPLE,
            "bytes": 1228800,
            "action": "keep",
            "because": "not_yet",
            "only_copy": False,
            "ended_at": "2026-12-02T09:31:12Z",
            "removes_at": "2026-12-09T09:31:12Z",
        }
    ],
    "totals": {
        "runs": 1,
        "store_bytes": 61440,
        "log_bytes": 0,
        "folder_bytes": 1228800,
        "removable_bytes": 0,
    },
    "failed": [],
}
_STORAGE_OUTPUT = (
    "one JSON object with the members items, totals and failed; action is remove, due (old "
    "enough, and this version does not remove it) or keep, because says why, and failed names "
    "what could not be read"
)
_GC_OUTPUT = (
    _STORAGE_OUTPUT + "; applied says whether it removed: then action may be removed or failed "
    "(with error), and totals has removed_bytes"
)
_GROUP_OUTPUT = "nothing; the command needs a subcommand"

CATALOGUE: dict[tuple[str, ...], CommandEntry] = {
    entry.path: entry
    for entry in (
        CommandEntry(
            path=(),
            summary="",
            description="Run coding-agent CLIs as supervised background workers.",
            output="one JSON object on standard output for every command except `mcp serve`",
            members=None,
            exit_codes=(0, 1, 2),
            example="agentsd --version",
        ),
        CommandEntry(
            path=("start",),
            summary="start one coding task in the background and print its run id",
            description=(
                "Start one coding task in a supervised background run and return at once with its "
                "run id; follow it with `status`, `wait` or `report`."
            ),
            output=_TASK_OUTPUT,
            members=("run_id", "state"),
            exit_codes=(0, 1, 2, 3, 17, 20, 24),
            example='agentsd start --repo ./project --task "explain what main() does"',
            sample=_json({"run_id": RUN_ID_SAMPLE, "state": "STARTING"}),
        ),
        CommandEntry(
            path=("run",),
            summary="start one coding task, wait for it and print the report",
            description=(
                "Start one coding task, wait for the run to end and print its stored report. "
                "The exit code is the one of the run's end state."
            ),
            output=_REPORT_OUTPUT,
            members=_REPORT_MEMBERS,
            exit_codes=(0, 1, 2, 3, 10, 13, 14, 16, 17, 18, 20, 24, 25),
            example='agentsd run --repo ./project --task "explain what main() does"',
            sample=_json(_REPORT),
        ),
        CommandEntry(
            path=("status",),
            summary="show where a run stands",
            description="Show where a run stands now; the exit code is 0 for every run state.",
            output=(
                "one JSON object with the members target, revision, run, route, owner_alive and "
                "stop, and a quarantine member while the run is held"
            ),
            members=("target", "revision", "run", "route", "owner_alive", "stop"),
            exit_codes=(0, 1, 2, 21),
            example=f"agentsd status {RUN_ID_SAMPLE}",
            sample=_json(_STATUS),
        ),
        CommandEntry(
            path=("list",),
            summary="list the newest runs, with their state",
            description=(
                "List the runs this account has started, the newest first, one entry per run. "
                "Use it to find a run id again. `--state`, `--provider` and `--task` (a task "
                "type) narrow the list and combine, as does `--caller-ref`, which matches the "
                "reference given at the start exactly; `--limit` bounds it, by default and at most "
                "as the `public` settings say. It only reads the run store at `store.path` "
                "(`config show` prints it) and creates no store; when that file does not exist "
                "yet, the list is empty and the exit code is 0."
            ),
            output=(
                "one JSON object with the members runs, count, limit and truncated; "
                "truncated is true when older runs exist"
            ),
            members=("runs", "count", "limit", "truncated"),
            exit_codes=(0, 1, 2),
            example="agentsd list --state RUNNING --limit 5",
            sample=_json(
                {
                    "runs": [
                        {
                            "run_id": RUN_ID_SAMPLE,
                            "task": "add a greeting file",
                            "task_type": "implement",
                            "mode": "write",
                            "provider": "anthropic",
                            "state": "TERMINAL",
                            "reason": "COMPLETED",
                            "branch": f"agentsd-run-{RUN_ID_SAMPLE}",
                            "accepted_at": "2026-12-02T09:30:00Z",
                            "finished_at": "2026-12-02T09:31:12Z",
                            "caller_ref": None,
                        }
                    ],
                    "count": 1,
                    "limit": 20,
                    "truncated": False,
                }
            ),
        ),
        CommandEntry(
            path=("storage",),
            summary="show what is stored and how much room it takes",
            description=(
                "Show everything that is stored: the text and report, the diagnostics and the "
                "folder of each run, the log files, and what lies in the run area without a run; "
                "for each, its size and when it may be removed at the earliest (the `[retention]` "
                "settings). A run folder that is the only copy of work is marked. It only reads."
            ),
            output=_STORAGE_OUTPUT,
            members=("items", "totals", "failed"),
            exit_codes=(0, 1, 2),
            example="agentsd storage --format text",
            sample=_json(_STORAGE),
        ),
        CommandEntry(
            path=("gc",),
            summary="show what a cleanup would remove, or remove it",
            description=(
                "Show what is old enough to be removed and what stays, and why; without `--apply` "
                "nothing is removed or changed. With `--apply`, remove the run folders that are "
                "due, with their diagnostics and worktree records, and the scratch the login "
                "check left; each is judged again just before it goes. A run folder goes also when "
                "its repository is away: the result branch stays in that repository. Text and "
                "reports that are "
                "due are listed and stay for now, and log files go at the next start. The only "
                "copy of a result and a quarantined run are never removed. `--older-than` with "
                "`--confirm` shortens the times of the data of runs for this call. Ages count "
                "only time in which the account was seen, so a wrong clock cannot make anything "
                "old at once."
            ),
            output=_GC_OUTPUT,
            members=("items", "totals", "failed", "applied"),
            exit_codes=(0, 1, 2),
            example="agentsd gc --format text",
            sample=_json(_STORAGE | {"applied": False}),
        ),
        CommandEntry(
            path=("log",),
            summary="read the work log",
            description=(
                "Read the work log of this account: what every command and run did, the oldest "
                "of the last records first. `--run` reads the log of one run; without it the "
                "daily files are read. `--since` and `--until` (ISO 8601 with `Z` or an offset; "
                "`since <= time < until`) and `--component` narrow it and combine; `--limit` "
                "bounds it, by default and at most as the `public` settings say. It only "
                "reads: it removes and locks nothing and writes only its own record, and it "
                "works when the log can no longer be written. A damaged line is counted and "
                "named, never hidden. The exit code is 0 for a log that describes failed runs."
            ),
            output=(
                "one JSON object with the members records (each as written), count, limit, "
                "truncated, bytes_bound_hit, source, run_id, damaged, unknown_version and notes"
            ),
            members=(
                "records",
                "count",
                "limit",
                "truncated",
                "bytes_bound_hit",
                "source",
                "run_id",
                "damaged",
                "unknown_version",
                "notes",
            ),
            exit_codes=(0, 1, 2, 21),
            example="agentsd log --since 2026-12-02T09:00:00Z --component supervisor",
            sample=_json(
                {
                    "records": [
                        {
                            "v": 1,
                            "time_utc": "2026-12-02T09:30:05.250000Z",
                            "time_local": "2026-12-02T10:30:05.250000+01:00",
                            "kind": "action",
                            "level": "info",
                            "author": {
                                "component": "cli",
                                "process_name": "agentsd",
                                "pid": 4242,
                                "process_start": 1796203800.5,
                                "boot_id": "6f1c2b7e-0d3a-4c55-9a18-2f4be7a1c9d0",
                                "run_id": None,
                                "provider": None,
                                "model": None,
                                "caller": "cli",
                            },
                            "action": "cli.command",
                            "exec": {
                                "argv": ["agentsd", "list"],
                                "cwd": "/work/project",
                                "env_names": ["HOME", "PATH"],
                            },
                            "result": None,
                            "data": {"command": "list", "exit_code": 0},
                        }
                    ],
                    "count": 1,
                    "limit": 200,
                    "truncated": False,
                    "bytes_bound_hit": False,
                    "source": "daily",
                    "run_id": None,
                    "damaged": {"count": 0, "where": []},
                    "unknown_version": {"count": 0, "where": []},
                    "notes": [],
                }
            ),
        ),
        CommandEntry(
            path=("wait",),
            summary="wait for a run to end",
            description=(
                "Wait until a run ends or the timeout passes; a signal ends the wait and leaves "
                "the run alone. The exit code is the one of the run's end state."
            ),
            output='one JSON object with the members completion ("READY" or "PENDING") and status',
            members=("completion", "status"),
            exit_codes=(0, 1, 2, 3, 10, 13, 14, 16, 17, 18, 21),
            example=f"agentsd wait {RUN_ID_SAMPLE} --timeout-s 60",
            sample=_json({"completion": "PENDING", "status": _STATUS}),
        ),
        CommandEntry(
            path=("stop",),
            summary="ask a run to stop",
            description="Ask a run to stop and say why; the answer says what the request did.",
            output="one JSON object with the members run_id, disposition and primary_cause",
            members=("run_id", "disposition", "primary_cause"),
            exit_codes=(0, 1, 2, 21),
            example=f'agentsd stop {RUN_ID_SAMPLE} --reason "no longer needed"',
            sample=_json(
                {"run_id": RUN_ID_SAMPLE, "disposition": "EFFECTIVE", "primary_cause": None}
            ),
        ),
        CommandEntry(
            path=("report",),
            summary="print the report of a finished run",
            description="Print the stored report of a run that has ended.",
            output=_REPORT_OUTPUT,
            members=_REPORT_MEMBERS,
            exit_codes=(0, 1, 2, 3, 21, 25),
            example=f"agentsd report {RUN_ID_SAMPLE}",
            sample=_json(_REPORT),
        ),
        CommandEntry(
            path=("quarantine",),
            summary="re-check or release a run held for leftover processes",
            description=(
                "Work with a run that is held (QUARANTINED) because a worker process could not be "
                "shown gone. The subcommand `resolve` looks at it again."
            ),
            output=_GROUP_OUTPUT,
            members=None,
            exit_codes=(0, 2),
            example=f"agentsd quarantine resolve {RUN_ID_SAMPLE}",
        ),
        CommandEntry(
            path=("quarantine", "resolve"),
            summary=(
                "look again at a held run (a process that started outside the run's life, "
                "before it or after its last sign of life, is never signalled); "
                "with --release and --confirm, release it"
            ),
            description=(
                "Look again at a held run. A process that started outside the run's life, before "
                "the run or after its last sign of life, is never signalled. With --release and "
                "--confirm (the run id repeated) the run is released at your risk."
            ),
            output="one JSON object with the members run_id, outcome and survivors",
            members=("run_id", "outcome", "survivors"),
            exit_codes=(0, 1, 2, 3, 21),
            example=f"agentsd quarantine resolve {RUN_ID_SAMPLE}",
            sample=_json({"run_id": RUN_ID_SAMPLE, "outcome": "SETTLED", "survivors": []}),
        ),
        CommandEntry(
            path=("mcp",),
            summary="serve the tools to an MCP client over standard input and output",
            description="Serve the agentsd tools to an MCP client; the subcommand is `serve`.",
            output=_GROUP_OUTPUT,
            members=None,
            exit_codes=(0, 2),
            example="agentsd mcp serve",
        ),
        CommandEntry(
            path=("help",),
            summary="show the help of a command",
            description=(
                "Show the help of a command, the same text as `agentsd <command> --help`; "
                "without a command, the help of agentsd itself."
            ),
            output="the help text of the command, as its --help prints it",
            members=None,
            exit_codes=(0, 2),
            example="agentsd help status",
        ),
        CommandEntry(
            path=("mcp", "serve"),
            summary="serve until the client closes the input",
            description=(
                "Serve the tools over standard input and output until the client closes the input."
            ),
            output="MCP messages on standard output, not JSON for a person",
            members=None,
            exit_codes=(0, 1, 2),
            example="agentsd mcp serve",
        ),
        CommandEntry(
            path=("config",),
            summary="show the settings of this account",
            description=(
                "Work with the settings of this account. The subcommand `init` creates the "
                "commented settings file; `show` prints the settings, with the source of "
                "each value."
            ),
            output=_GROUP_OUTPUT,
            members=None,
            exit_codes=(0, 2),
            example="agentsd config show --effective --explain",
        ),
        CommandEntry(
            path=("config", "init"),
            summary="create the commented settings file of this account",
            description=(
                "Create the settings file of this account, with every setting written as a "
                "commented-out line, so the file changes nothing until a line is edited. The "
                "command never overwrites: when a file or a link is already at the place, it "
                "fails and names the path, and that file is left as it is. The file and any "
                "folder made for it are readable by the owner only. There is no flag that "
                "overwrites."
            ),
            output="one JSON object with the members path and created",
            members=("path", "created"),
            exit_codes=(0, 1, 2),
            example="agentsd config init",
            sample=_json(
                {"path": "/home/example/.config/agents-dispatcher/settings.toml", "created": True}
            ),
        ),
        CommandEntry(
            path=("config", "show"),
            summary="show the settings of this account and where each value comes from",
            description=(
                "Show the settings the account's own file sets. With --effective, show every "
                "setting after the file is merged over the shipped defaults; with --explain, "
                "name the source of each value, `default` or `user`. A value is shown as it is "
                "written, so a location keeps its leading token. The command reads the file and "
                "changes nothing; a file that a run would refuse is refused here too."
            ),
            output="one JSON object with the members settings_file, effective and values",
            members=("settings_file", "effective", "values"),
            exit_codes=(0, 1, 2),
            example="agentsd config show --effective --explain",
            sample=_json(
                {
                    "settings_file": {
                        "path": "/home/example/.config/agents-dispatcher/settings.toml",
                        "exists": True,
                    },
                    "effective": True,
                    "values": [
                        {
                            "key": "store.path",
                            "value": "@account-state/agents-dispatcher",
                            "source": "default",
                        },
                        {"key": "watchdog.startup_s", "value": "45", "source": "user"},
                    ],
                }
            ),
        ),
    )
}
