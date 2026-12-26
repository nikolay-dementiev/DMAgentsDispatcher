# agentsd command line reference

This file is generated from the command catalogue. Do not edit it by hand: run `python -m tests.support.cli_docs --write` from the repository root.

`agentsd` prints its answer as one JSON object on standard output (`mcp serve` speaks MCP instead). `--format text` shows the same answer for a person; `--json` and `--format json` are the default, and when several are given the last one wins. Every answer has the same six members: `schema_version`, `operation`, `ok`, `result`, `warnings` and `attention` (the README explains them under "The reply"). `result` holds either `success`, the object described for each command below, or `error`, with `code`, `message` and, where they apply, `run_id` and `rejection`; with `--format text` it is shown as text. A command line that cannot be read (a missing argument, a malformed run id or number, an unknown format, `--format text` before the command) fails in JSON whatever the flags say. Once it has been read, a refusal is shown in the chosen format, for example leftover unknown words, a rule between flags such as `--release` without `--confirm`, or a value the command refuses such as a blank `--task`. When `start` or `run` fails after the run was recorded, the error has a `run_id` member, and `agentsd status <run id>` shows that run. A failure that recorded no run, such as a refused argument or a rejection, has no such member. Messages for a person also go to standard error, and the exit code says how the command ended. The text form is for a person and is not a parsing contract; `agentsd help <command>` shows what `--help` of that command shows.

Every command answers `-h` and `--help` with its arguments, its output, its exit codes and an example; `agentsd --version` prints the version.

## Exit codes

| Exit code | Meaning |
|---|---|
| 0 | completed (`start`, `status`, `stop` and `wait` also use 0 for "done what you asked") |
| 1 | the run could not be set up, an unexpected error occurred, or `quarantine resolve` settled the run but a warning followed |
| 2 | invalid input or settings, an unknown task type, or the directory is not a Git work tree |
| 3 | pending: `wait` timed out or was interrupted, `report` of an unfinished run, or a run that is QUARANTINED (`wait`, `agentsd run` and `quarantine resolve` return at once with it) |
| 10 | the worker failed, or the run could not be completed (the report says why) |
| 13 | stopped |
| 14 | orphaned (the supervisor died or could not store the end; `wait` closes the run and stops its worker) |
| 16 | a resource limit was hit |
| 17 | the worker never started |
| 18 | the work log could not be written: the run was stopped, or its result not published |
| 20 | the submission was rejected: no provider of the chain could take the task |
| 21 | unknown run id |
| 24 | a write task type that `security.allow_write_tasks` does not list |
| 25 | the report is unavailable |

## Commands

### `agentsd start`

Start one coding task in a supervised background run and return at once with its run id; follow it with `status`, `wait` or `report`.

Usage: `agentsd start [--format FORMAT] [--json] --repo REPO --task TASK [--task-type TASK_TYPE] [--provider PROVIDER] [--caller-ref CALLER_REF] [--hard-s HARD_S] [--memory-bytes MEMORY_BYTES]`

| Argument | Meaning |
|---|---|
| `--format FORMAT` | how the answer is shown: json (the default, for programs) or text (for a person, not a parsing contract); when several are given, the last one wins |
| `--json` | same as --format json |
| `--repo REPO` (required) | path inside a local Git working tree |
| `--task TASK` (required) | the task text; sent on standard input |
| `--task-type TASK_TYPE` | the kind of task: sets its mode (read or write) and the providers tried, in order |
| `--provider PROVIDER` | use only this provider of the task's chain, with no fallback |
| `--caller-ref CALLER_REF` | your own reference for the run, up to 128 ASCII characters; shown by status and list |
| `--hard-s HARD_S` | override the hard time limit, in seconds |
| `--memory-bytes MEMORY_BYTES` | override the memory limit, in bytes |

Output: one JSON object with the members run_id and state; when no provider takes the task, a recommendation object (exit 0) or, on exit 20, an error with the rejection inside it instead.

```json
{
  "run_id": "0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "state": "STARTING"
}
```

Exit codes:

| Exit code | Meaning |
|---|---|
| 0 | completed (`start`, `status`, `stop` and `wait` also use 0 for "done what you asked") |
| 1 | the run could not be set up, an unexpected error occurred, or `quarantine resolve` settled the run but a warning followed |
| 2 | invalid input or settings, an unknown task type, or the directory is not a Git work tree |
| 3 | pending: `wait` timed out or was interrupted, `report` of an unfinished run, or a run that is QUARANTINED (`wait`, `agentsd run` and `quarantine resolve` return at once with it) |
| 17 | the worker never started |
| 20 | the submission was rejected: no provider of the chain could take the task |
| 24 | a write task type that `security.allow_write_tasks` does not list |

Example:

```bash
agentsd start --repo ./project --task "explain what main() does"
```

### `agentsd run`

Start one coding task, wait for the run to end and print its stored report. The exit code is the one of the run's end state.

Usage: `agentsd run [--format FORMAT] [--json] --repo REPO --task TASK [--task-type TASK_TYPE] [--provider PROVIDER] [--caller-ref CALLER_REF] [--hard-s HARD_S] [--memory-bytes MEMORY_BYTES]`

| Argument | Meaning |
|---|---|
| `--format FORMAT` | how the answer is shown: json (the default, for programs) or text (for a person, not a parsing contract); when several are given, the last one wins |
| `--json` | same as --format json |
| `--repo REPO` (required) | path inside a local Git working tree |
| `--task TASK` (required) | the task text; sent on standard input |
| `--task-type TASK_TYPE` | the kind of task: sets its mode (read or write) and the providers tried, in order |
| `--provider PROVIDER` | use only this provider of the task's chain, with no fallback |
| `--caller-ref CALLER_REF` | your own reference for the run, up to 128 ASCII characters; shown by status and list |
| `--hard-s HARD_S` | override the hard time limit, in seconds |
| `--memory-bytes MEMORY_BYTES` | override the memory limit, in bytes |

Output: the stored report of the run as one JSON object; for a run that has not ended, an object with "completion": "PENDING" and the status.

```json
{
  "run_id": "0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "state": "TERMINAL",
  "terminal_reason": "COMPLETED",
  "problem": null,
  "task_type": "review",
  "mode": "read",
  "provider": "anthropic",
  "repo": "/work/project",
  "base_commit": "0123456789abcdef0123456789abcdef01234567",
  "branch": null,
  "commits_on_branch": 0,
  "worker": {
    "cli_version": "2.1.304",
    "exit_status": 0,
    "model": "claude-sonnet-5-5",
    "model_source": "reported"
  },
  "route": [
    {
      "provider": "anthropic",
      "disposition": "SELECTED",
      "problems": [],
      "model": "claude-sonnet-5-5",
      "effort": "medium"
    }
  ],
  "duration_s": 12.5,
  "limits": {
    "configured": {
      "hard_s": 3600.0,
      "memory_bytes": 4294967296
    },
    "hit": null
  },
  "survivors": [],
  "result_text": "main() parses the arguments and starts the loop.",
  "notes": []
}
```

Exit codes:

| Exit code | Meaning |
|---|---|
| 0 | completed (`start`, `status`, `stop` and `wait` also use 0 for "done what you asked") |
| 1 | the run could not be set up, an unexpected error occurred, or `quarantine resolve` settled the run but a warning followed |
| 2 | invalid input or settings, an unknown task type, or the directory is not a Git work tree |
| 3 | pending: `wait` timed out or was interrupted, `report` of an unfinished run, or a run that is QUARANTINED (`wait`, `agentsd run` and `quarantine resolve` return at once with it) |
| 10 | the worker failed, or the run could not be completed (the report says why) |
| 13 | stopped |
| 14 | orphaned (the supervisor died or could not store the end; `wait` closes the run and stops its worker) |
| 16 | a resource limit was hit |
| 17 | the worker never started |
| 18 | the work log could not be written: the run was stopped, or its result not published |
| 20 | the submission was rejected: no provider of the chain could take the task |
| 24 | a write task type that `security.allow_write_tasks` does not list |
| 25 | the report is unavailable |

Example:

```bash
agentsd run --repo ./project --task "explain what main() does"
```

### `agentsd status`

Show where a run stands now; the exit code is 0 for every run state.

Usage: `agentsd status [--format FORMAT] [--json] RUN_ID`

| Argument | Meaning |
|---|---|
| `--format FORMAT` | how the answer is shown: json (the default, for programs) or text (for a person, not a parsing contract); when several are given, the last one wins |
| `--json` | same as --format json |
| `RUN_ID` (required) | the run id that `start` printed |

Output: one JSON object with the members target, revision, run, route, owner_alive and stop, and a quarantine member while the run is held.

```json
{
  "target": {
    "run_id": "0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
  },
  "revision": 3,
  "run": {
    "run_id": "0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
    "task": "explain what main() does",
    "task_type": "review",
    "mode": "read",
    "provider": "anthropic",
    "state": "RUNNING",
    "reason": null,
    "branch": null,
    "caller_ref": "ticket-42"
  },
  "route": [
    {
      "provider": "anthropic",
      "disposition": "SELECTED",
      "problems": [],
      "model": "claude-sonnet-5-5",
      "effort": "medium"
    }
  ],
  "owner_alive": true,
  "stop": null
}
```

Exit codes:

| Exit code | Meaning |
|---|---|
| 0 | completed (`start`, `status`, `stop` and `wait` also use 0 for "done what you asked") |
| 1 | the run could not be set up, an unexpected error occurred, or `quarantine resolve` settled the run but a warning followed |
| 2 | invalid input or settings, an unknown task type, or the directory is not a Git work tree |
| 21 | unknown run id |

Example:

```bash
agentsd status 0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e
```

### `agentsd list`

List the runs this account has started, the newest first, one entry per run. Use it to find a run id again. `--state`, `--provider` and `--task` (a task type) narrow the list and combine, as does `--caller-ref`, which matches the reference given at the start exactly; `--limit` bounds it, by default and at most as the `public` settings say. It only reads the run store at `store.path` (`config show` prints it) and creates no store; when that file does not exist yet, the list is empty and the exit code is 0.

Usage: `agentsd list [--format FORMAT] [--json] [--state STATE] [--provider PROVIDER] [--task TASK] [--caller-ref CALLER_REF] [--limit LIMIT]`

| Argument | Meaning |
|---|---|
| `--format FORMAT` | how the answer is shown: json (the default, for programs) or text (for a person, not a parsing contract); when several are given, the last one wins |
| `--json` | same as --format json |
| `--state STATE` | only runs in this state |
| `--provider PROVIDER` | only runs on this provider |
| `--task TASK` | only runs of this task type |
| `--caller-ref CALLER_REF` | only runs with exactly this reference |
| `--limit LIMIT` | show at most this many runs |

Output: one JSON object with the members runs, count, limit and truncated; truncated is true when older runs exist.

```json
{
  "runs": [
    {
      "run_id": "0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
      "task": "add a greeting file",
      "task_type": "implement",
      "mode": "write",
      "provider": "anthropic",
      "state": "TERMINAL",
      "reason": "COMPLETED",
      "branch": "agentsd-run-0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
      "accepted_at": "2026-12-02T09:30:00Z",
      "finished_at": "2026-12-02T09:31:12Z",
      "caller_ref": null
    }
  ],
  "count": 1,
  "limit": 20,
  "truncated": false
}
```

Exit codes:

| Exit code | Meaning |
|---|---|
| 0 | completed (`start`, `status`, `stop` and `wait` also use 0 for "done what you asked") |
| 1 | the run could not be set up, an unexpected error occurred, or `quarantine resolve` settled the run but a warning followed |
| 2 | invalid input or settings, an unknown task type, or the directory is not a Git work tree |

Example:

```bash
agentsd list --state RUNNING --limit 5
```

### `agentsd storage`

Show everything that is stored: the text and report, the diagnostics and the folder of each run, the log files, and what lies in the run area without a run; for each, its size and when it may be removed at the earliest (the `[retention]` settings). A run folder that is the only copy of work is marked. It only reads.

Usage: `agentsd storage [--format FORMAT] [--json]`

| Argument | Meaning |
|---|---|
| `--format FORMAT` | how the answer is shown: json (the default, for programs) or text (for a person, not a parsing contract); when several are given, the last one wins |
| `--json` | same as --format json |

Output: one JSON object with the members items, totals and failed; action is remove, due (old enough, and this version does not remove it) or keep, because says why, and failed names what could not be read.

```json
{
  "items": [
    {
      "run_id": "0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
      "kind": "folder",
      "path": "/work/state/runs/agentsd-run-0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
      "bytes": 1228800,
      "action": "keep",
      "because": "not_yet",
      "only_copy": false,
      "ended_at": "2026-12-02T09:31:12Z",
      "removes_at": "2026-12-09T09:31:12Z"
    }
  ],
  "totals": {
    "runs": 1,
    "store_bytes": 61440,
    "log_bytes": 0,
    "folder_bytes": 1228800,
    "removable_bytes": 0
  },
  "failed": []
}
```

Exit codes:

| Exit code | Meaning |
|---|---|
| 0 | completed (`start`, `status`, `stop` and `wait` also use 0 for "done what you asked") |
| 1 | the run could not be set up, an unexpected error occurred, or `quarantine resolve` settled the run but a warning followed |
| 2 | invalid input or settings, an unknown task type, or the directory is not a Git work tree |

Example:

```bash
agentsd storage --format text
```

### `agentsd gc`

Show what is old enough to be removed and what stays, and why; without `--apply` nothing is removed or changed. With `--apply`, remove the run folders that are due, with their diagnostics and worktree records, and the scratch the login check left; each is judged again just before it goes. A run folder goes also when its repository is away: the result branch stays in that repository. Text and reports that are due are listed and stay for now, and log files go at the next start. The only copy of a result and a quarantined run are never removed. `--older-than` with `--confirm` shortens the times of the data of runs for this call. Ages count only time in which the account was seen, so a wrong clock cannot make anything old at once.

Usage: `agentsd gc [--format FORMAT] [--json] [--apply] [--older-than OLDER_THAN] [--confirm]`

| Argument | Meaning |
|---|---|
| `--format FORMAT` | how the answer is shown: json (the default, for programs) or text (for a person, not a parsing contract); when several are given, the last one wins |
| `--json` | same as --format json |
| `--apply` | remove what the preview lists |
| `--older-than OLDER_THAN` | for this call only, how old is old enough, as 2d or 36h |
| `--confirm` | needed together with --older-than |

Output: one JSON object with the members items, totals and failed; action is remove, due (old enough, and this version does not remove it) or keep, because says why, and failed names what could not be read; applied says whether it removed: then action may be removed or failed (with error), and totals has removed_bytes.

```json
{
  "items": [
    {
      "run_id": "0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
      "kind": "folder",
      "path": "/work/state/runs/agentsd-run-0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
      "bytes": 1228800,
      "action": "keep",
      "because": "not_yet",
      "only_copy": false,
      "ended_at": "2026-12-02T09:31:12Z",
      "removes_at": "2026-12-09T09:31:12Z"
    }
  ],
  "totals": {
    "runs": 1,
    "store_bytes": 61440,
    "log_bytes": 0,
    "folder_bytes": 1228800,
    "removable_bytes": 0
  },
  "failed": [],
  "applied": false
}
```

Exit codes:

| Exit code | Meaning |
|---|---|
| 0 | completed (`start`, `status`, `stop` and `wait` also use 0 for "done what you asked") |
| 1 | the run could not be set up, an unexpected error occurred, or `quarantine resolve` settled the run but a warning followed |
| 2 | invalid input or settings, an unknown task type, or the directory is not a Git work tree |

Example:

```bash
agentsd gc --format text
```

### `agentsd log`

Read the work log of this account: what every command and run did, the oldest of the last records first. `--run` reads the log of one run; without it the daily files are read. `--since` and `--until` (ISO 8601 with `Z` or an offset; `since <= time < until`) and `--component` narrow it and combine; `--limit` bounds it, by default and at most as the `public` settings say. It only reads: it removes and locks nothing and writes only its own record, and it works when the log can no longer be written. A damaged line is counted and named, never hidden. The exit code is 0 for a log that describes failed runs.

Usage: `agentsd log [--format FORMAT] [--json] [--run RUN_ID] [--since SINCE] [--until UNTIL] [--component COMPONENT] [--limit LIMIT]`

| Argument | Meaning |
|---|---|
| `--format FORMAT` | how the answer is shown: json (the default, for programs) or text (for a person, not a parsing contract); when several are given, the last one wins |
| `--json` | same as --format json |
| `--run RUN_ID` | read the log of this run only |
| `--since SINCE` | only records at or after this time |
| `--until UNTIL` | only records before this time |
| `--component COMPONENT` | only records of this component |
| `--limit LIMIT` | show at most this many records |

Output: one JSON object with the members records (each as written), count, limit, truncated, bytes_bound_hit, source, run_id, damaged, unknown_version and notes.

```json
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
        "run_id": null,
        "provider": null,
        "model": null,
        "caller": "cli"
      },
      "action": "cli.command",
      "exec": {
        "argv": [
          "agentsd",
          "list"
        ],
        "cwd": "/work/project",
        "env_names": [
          "HOME",
          "PATH"
        ]
      },
      "result": null,
      "data": {
        "command": "list",
        "exit_code": 0
      }
    }
  ],
  "count": 1,
  "limit": 200,
  "truncated": false,
  "bytes_bound_hit": false,
  "source": "daily",
  "run_id": null,
  "damaged": {
    "count": 0,
    "where": []
  },
  "unknown_version": {
    "count": 0,
    "where": []
  },
  "notes": []
}
```

Exit codes:

| Exit code | Meaning |
|---|---|
| 0 | completed (`start`, `status`, `stop` and `wait` also use 0 for "done what you asked") |
| 1 | the run could not be set up, an unexpected error occurred, or `quarantine resolve` settled the run but a warning followed |
| 2 | invalid input or settings, an unknown task type, or the directory is not a Git work tree |
| 21 | unknown run id |

Example:

```bash
agentsd log --since 2026-12-02T09:00:00Z --component supervisor
```

### `agentsd wait`

Wait until a run ends or the timeout passes; a signal ends the wait and leaves the run alone. The exit code is the one of the run's end state.

Usage: `agentsd wait [--format FORMAT] [--json] RUN_ID [--timeout-s TIMEOUT_S]`

| Argument | Meaning |
|---|---|
| `--format FORMAT` | how the answer is shown: json (the default, for programs) or text (for a person, not a parsing contract); when several are given, the last one wins |
| `--json` | same as --format json |
| `RUN_ID` (required) | the run id that `start` printed |
| `--timeout-s TIMEOUT_S` | give up waiting after this long |

Output: one JSON object with the members completion ("READY" or "PENDING") and status.

```json
{
  "completion": "PENDING",
  "status": {
    "target": {
      "run_id": "0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
    },
    "revision": 3,
    "run": {
      "run_id": "0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
      "task": "explain what main() does",
      "task_type": "review",
      "mode": "read",
      "provider": "anthropic",
      "state": "RUNNING",
      "reason": null,
      "branch": null,
      "caller_ref": "ticket-42"
    },
    "route": [
      {
        "provider": "anthropic",
        "disposition": "SELECTED",
        "problems": [],
        "model": "claude-sonnet-5-5",
        "effort": "medium"
      }
    ],
    "owner_alive": true,
    "stop": null
  }
}
```

Exit codes:

| Exit code | Meaning |
|---|---|
| 0 | completed (`start`, `status`, `stop` and `wait` also use 0 for "done what you asked") |
| 1 | the run could not be set up, an unexpected error occurred, or `quarantine resolve` settled the run but a warning followed |
| 2 | invalid input or settings, an unknown task type, or the directory is not a Git work tree |
| 3 | pending: `wait` timed out or was interrupted, `report` of an unfinished run, or a run that is QUARANTINED (`wait`, `agentsd run` and `quarantine resolve` return at once with it) |
| 10 | the worker failed, or the run could not be completed (the report says why) |
| 13 | stopped |
| 14 | orphaned (the supervisor died or could not store the end; `wait` closes the run and stops its worker) |
| 16 | a resource limit was hit |
| 17 | the worker never started |
| 18 | the work log could not be written: the run was stopped, or its result not published |
| 21 | unknown run id |

Example:

```bash
agentsd wait 0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e --timeout-s 60
```

### `agentsd stop`

Ask a run to stop and say why; the answer says what the request did.

Usage: `agentsd stop [--format FORMAT] [--json] RUN_ID --reason REASON`

| Argument | Meaning |
|---|---|
| `--format FORMAT` | how the answer is shown: json (the default, for programs) or text (for a person, not a parsing contract); when several are given, the last one wins |
| `--json` | same as --format json |
| `RUN_ID` (required) | the run id that `start` printed |
| `--reason REASON` (required) | why the run is stopped |

Output: one JSON object with the members run_id, disposition and primary_cause.

```json
{
  "run_id": "0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "disposition": "EFFECTIVE",
  "primary_cause": null
}
```

Exit codes:

| Exit code | Meaning |
|---|---|
| 0 | completed (`start`, `status`, `stop` and `wait` also use 0 for "done what you asked") |
| 1 | the run could not be set up, an unexpected error occurred, or `quarantine resolve` settled the run but a warning followed |
| 2 | invalid input or settings, an unknown task type, or the directory is not a Git work tree |
| 21 | unknown run id |

Example:

```bash
agentsd stop 0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e --reason "no longer needed"
```

### `agentsd report`

Print the stored report of a run that has ended.

Usage: `agentsd report [--format FORMAT] [--json] RUN_ID`

| Argument | Meaning |
|---|---|
| `--format FORMAT` | how the answer is shown: json (the default, for programs) or text (for a person, not a parsing contract); when several are given, the last one wins |
| `--json` | same as --format json |
| `RUN_ID` (required) | the run id that `start` printed |

Output: the stored report of the run as one JSON object; for a run that has not ended, an object with "completion": "PENDING" and the status.

```json
{
  "run_id": "0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "state": "TERMINAL",
  "terminal_reason": "COMPLETED",
  "problem": null,
  "task_type": "review",
  "mode": "read",
  "provider": "anthropic",
  "repo": "/work/project",
  "base_commit": "0123456789abcdef0123456789abcdef01234567",
  "branch": null,
  "commits_on_branch": 0,
  "worker": {
    "cli_version": "2.1.304",
    "exit_status": 0,
    "model": "claude-sonnet-5-5",
    "model_source": "reported"
  },
  "route": [
    {
      "provider": "anthropic",
      "disposition": "SELECTED",
      "problems": [],
      "model": "claude-sonnet-5-5",
      "effort": "medium"
    }
  ],
  "duration_s": 12.5,
  "limits": {
    "configured": {
      "hard_s": 3600.0,
      "memory_bytes": 4294967296
    },
    "hit": null
  },
  "survivors": [],
  "result_text": "main() parses the arguments and starts the loop.",
  "notes": []
}
```

Exit codes:

| Exit code | Meaning |
|---|---|
| 0 | completed (`start`, `status`, `stop` and `wait` also use 0 for "done what you asked") |
| 1 | the run could not be set up, an unexpected error occurred, or `quarantine resolve` settled the run but a warning followed |
| 2 | invalid input or settings, an unknown task type, or the directory is not a Git work tree |
| 3 | pending: `wait` timed out or was interrupted, `report` of an unfinished run, or a run that is QUARANTINED (`wait`, `agentsd run` and `quarantine resolve` return at once with it) |
| 21 | unknown run id |
| 25 | the report is unavailable |

Example:

```bash
agentsd report 0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e
```

### `agentsd quarantine`

Work with a run that is held (QUARANTINED) because a worker process could not be shown gone. The subcommand `resolve` looks at it again.

Usage: `agentsd quarantine`

Output: nothing; the command needs a subcommand.

Exit codes:

| Exit code | Meaning |
|---|---|
| 0 | completed (`start`, `status`, `stop` and `wait` also use 0 for "done what you asked") |
| 2 | invalid input or settings, an unknown task type, or the directory is not a Git work tree |

Example:

```bash
agentsd quarantine resolve 0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e
```

### `agentsd quarantine resolve`

Look again at a held run. A process that started outside the run's life, before the run or after its last sign of life, is never signalled. With --release and --confirm (the run id repeated) the run is released at your risk.

Usage: `agentsd quarantine resolve [--format FORMAT] [--json] RUN_ID [--release] [--confirm CONFIRM]`

| Argument | Meaning |
|---|---|
| `--format FORMAT` | how the answer is shown: json (the default, for programs) or text (for a person, not a parsing contract); when several are given, the last one wins |
| `--json` | same as --format json |
| `RUN_ID` (required) | the run id that `start` printed |
| `--release` | accept the risk of leftover processes and end the run (needs --confirm) |
| `--confirm CONFIRM` | repeat the run id to confirm a release |

Output: one JSON object with the members run_id, outcome and survivors.

```json
{
  "run_id": "0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "outcome": "SETTLED",
  "survivors": []
}
```

Exit codes:

| Exit code | Meaning |
|---|---|
| 0 | completed (`start`, `status`, `stop` and `wait` also use 0 for "done what you asked") |
| 1 | the run could not be set up, an unexpected error occurred, or `quarantine resolve` settled the run but a warning followed |
| 2 | invalid input or settings, an unknown task type, or the directory is not a Git work tree |
| 3 | pending: `wait` timed out or was interrupted, `report` of an unfinished run, or a run that is QUARANTINED (`wait`, `agentsd run` and `quarantine resolve` return at once with it) |
| 21 | unknown run id |

Example:

```bash
agentsd quarantine resolve 0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e
```

### `agentsd mcp`

Serve the agentsd tools to an MCP client; the subcommand is `serve`.

Usage: `agentsd mcp`

Output: nothing; the command needs a subcommand.

Exit codes:

| Exit code | Meaning |
|---|---|
| 0 | completed (`start`, `status`, `stop` and `wait` also use 0 for "done what you asked") |
| 2 | invalid input or settings, an unknown task type, or the directory is not a Git work tree |

Example:

```bash
agentsd mcp serve
```

### `agentsd help`

Show the help of a command, the same text as `agentsd <command> --help`; without a command, the help of agentsd itself.

Usage: `agentsd help TOPIC`

| Argument | Meaning |
|---|---|
| `TOPIC` (required) | the command to show, for example: quarantine |

Output: the help text of the command, as its --help prints it.

Exit codes:

| Exit code | Meaning |
|---|---|
| 0 | completed (`start`, `status`, `stop` and `wait` also use 0 for "done what you asked") |
| 2 | invalid input or settings, an unknown task type, or the directory is not a Git work tree |

Example:

```bash
agentsd help status
```

### `agentsd mcp serve`

Serve the tools over standard input and output until the client closes the input.

Usage: `agentsd mcp serve`

Output: MCP messages on standard output, not JSON for a person.

Exit codes:

| Exit code | Meaning |
|---|---|
| 0 | completed (`start`, `status`, `stop` and `wait` also use 0 for "done what you asked") |
| 1 | the run could not be set up, an unexpected error occurred, or `quarantine resolve` settled the run but a warning followed |
| 2 | invalid input or settings, an unknown task type, or the directory is not a Git work tree |

Example:

```bash
agentsd mcp serve
```

### `agentsd config`

Work with the settings of this account. The subcommand `init` creates the commented settings file; `show` prints the settings, with the source of each value.

Usage: `agentsd config`

Output: nothing; the command needs a subcommand.

Exit codes:

| Exit code | Meaning |
|---|---|
| 0 | completed (`start`, `status`, `stop` and `wait` also use 0 for "done what you asked") |
| 2 | invalid input or settings, an unknown task type, or the directory is not a Git work tree |

Example:

```bash
agentsd config show --effective --explain
```

### `agentsd config init`

Create the settings file of this account, with every setting written as a commented-out line, so the file changes nothing until a line is edited. The command never overwrites: when a file or a link is already at the place, it fails and names the path, and that file is left as it is. The file and any folder made for it are readable by the owner only. There is no flag that overwrites.

Usage: `agentsd config init [--format FORMAT] [--json]`

| Argument | Meaning |
|---|---|
| `--format FORMAT` | how the answer is shown: json (the default, for programs) or text (for a person, not a parsing contract); when several are given, the last one wins |
| `--json` | same as --format json |

Output: one JSON object with the members path and created.

```json
{
  "path": "/home/example/.config/agents-dispatcher/settings.toml",
  "created": true
}
```

Exit codes:

| Exit code | Meaning |
|---|---|
| 0 | completed (`start`, `status`, `stop` and `wait` also use 0 for "done what you asked") |
| 1 | the run could not be set up, an unexpected error occurred, or `quarantine resolve` settled the run but a warning followed |
| 2 | invalid input or settings, an unknown task type, or the directory is not a Git work tree |

Example:

```bash
agentsd config init
```

### `agentsd config show`

Show the settings the account's own file sets. With --effective, show every setting after the file is merged over the shipped defaults; with --explain, name the source of each value, `default` or `user`. A value is shown as it is written, so a location keeps its leading token. The command reads the file and changes nothing; a file that a run would refuse is refused here too.

Usage: `agentsd config show [--format FORMAT] [--json] [--effective] [--explain]`

| Argument | Meaning |
|---|---|
| `--format FORMAT` | how the answer is shown: json (the default, for programs) or text (for a person, not a parsing contract); when several are given, the last one wins |
| `--json` | same as --format json |
| `--effective` | show every setting, not only the file's own |
| `--explain` | name the source of each value: default or user |

Output: one JSON object with the members settings_file, effective and values.

```json
{
  "settings_file": {
    "path": "/home/example/.config/agents-dispatcher/settings.toml",
    "exists": true
  },
  "effective": true,
  "values": [
    {
      "key": "store.path",
      "value": "@account-state/agents-dispatcher",
      "source": "default"
    },
    {
      "key": "watchdog.startup_s",
      "value": "45",
      "source": "user"
    }
  ]
}
```

Exit codes:

| Exit code | Meaning |
|---|---|
| 0 | completed (`start`, `status`, `stop` and `wait` also use 0 for "done what you asked") |
| 1 | the run could not be set up, an unexpected error occurred, or `quarantine resolve` settled the run but a warning followed |
| 2 | invalid input or settings, an unknown task type, or the directory is not a Git work tree |

Example:

```bash
agentsd config show --effective --explain
```
