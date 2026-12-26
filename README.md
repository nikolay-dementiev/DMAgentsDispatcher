# agents-dispatcher

Run coding-agent CLIs as supervised background workers, with routing, quota
awareness and a watchdog.

Status: pre-release. A task runs on one worker, Codex or Claude Code, chosen by the provider chain.

## Command line

`agentsd` is the whole interface: a task is started, followed and reported through these commands, and
an MCP client reaches the same operations through `agentsd mcp serve`.

<!-- cli-section:start -->
`agentsd` prints its answer as one JSON object on standard output (`mcp serve` speaks MCP instead). `--format text` shows the same answer for a person; `--json` and `--format json` are the default, and when several are given the last one wins. Every answer has the same six members: `schema_version`, `operation`, `ok`, `result`, `warnings` and `attention` (the README explains them under "The reply"). `result` holds either `success`, the object described for each command below, or `error`, with `code`, `message` and, where they apply, `run_id` and `rejection`; with `--format text` it is shown as text. A command line that cannot be read (a missing argument, a malformed run id or number, an unknown format, `--format text` before the command) fails in JSON whatever the flags say. Once it has been read, a refusal is shown in the chosen format, for example leftover unknown words, a rule between flags such as `--release` without `--confirm`, or a value the command refuses such as a blank `--task`. When `start` or `run` fails after the run was recorded, the error has a `run_id` member, and `agentsd status <run id>` shows that run. A failure that recorded no run, such as a refused argument or a rejection, has no such member. Messages for a person also go to standard error, and the exit code says how the command ended. The text form is for a person and is not a parsing contract; `agentsd help <command>` shows what `--help` of that command shows.

| Command | What it does | Example |
|---|---|---|
| `agentsd start` | Start one coding task in a supervised background run and return at once with its run id; follow it with `status`, `wait` or `report`. | `agentsd start --repo ./project --task "explain what main() does"` |
| `agentsd run` | Start one coding task, wait for the run to end and print its stored report. | `agentsd run --repo ./project --task "explain what main() does"` |
| `agentsd status` | Show where a run stands now; the exit code is 0 for every run state. | `agentsd status 0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e` |
| `agentsd list` | List the runs this account has started, the newest first, one entry per run. | `agentsd list --state RUNNING --limit 5` |
| `agentsd storage` | Show everything that is stored: the text and report, the diagnostics and the folder of each run, the log files, and what lies in the run area without a run; for each, its size and when it may be removed at the earliest (the `[retention]` settings). | `agentsd storage --format text` |
| `agentsd gc` | Show what is old enough to be removed and what stays, and why; without `--apply` nothing is removed or changed. | `agentsd gc --format text` |
| `agentsd log` | Read the work log of this account: what every command and run did, the oldest of the last records first. | `agentsd log --since 2026-12-02T09:00:00Z --component supervisor` |
| `agentsd wait` | Wait until a run ends or the timeout passes; a signal ends the wait and leaves the run alone. | `agentsd wait 0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e --timeout-s 60` |
| `agentsd stop` | Ask a run to stop and say why; the answer says what the request did. | `agentsd stop 0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e --reason "no longer needed"` |
| `agentsd report` | Print the stored report of a run that has ended. | `agentsd report 0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e` |
| `agentsd quarantine` | Work with a run that is held (QUARANTINED) because a worker process could not be shown gone. | `agentsd quarantine resolve 0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e` |
| `agentsd quarantine resolve` | Look again at a held run. | `agentsd quarantine resolve 0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e` |
| `agentsd mcp` | Serve the agentsd tools to an MCP client; the subcommand is `serve`. | `agentsd mcp serve` |
| `agentsd help` | Show the help of a command, the same text as `agentsd <command> --help`; without a command, the help of agentsd itself. | `agentsd help status` |
| `agentsd mcp serve` | Serve the tools over standard input and output until the client closes the input. | `agentsd mcp serve` |
| `agentsd config` | Work with the settings of this account. | `agentsd config show --effective --explain` |
| `agentsd config init` | Create the settings file of this account, with every setting written as a commented-out line, so the file changes nothing until a line is edited. | `agentsd config init` |
| `agentsd config show` | Show the settings the account's own file sets. | `agentsd config show --effective --explain` |

Every command answers `--help`. The full reference, with the JSON each command prints and its exit codes, is [docs/cli.md](docs/cli.md).
<!-- cli-section:end -->

### The reply

Every command, and every MCP tool, answers with one object. All six members are always there:

```json
{
  "schema_version": 1,
  "operation": "wait",
  "ok": false,
  "result": {"success": {"completion": "READY", "status": {"run": {"reason": "FAILED"}}}},
  "warnings": [],
  "attention": []
}
```

- `operation` is what was done: the command or tool name, `quarantine.resolve`, `config.show`,
  `config.init`. A submission with a provider is `start`, without one `route`. It is `null` when
  nothing was recognised.
- `result` says whether the call worked: it has exactly one member, `success` (the object of the
  command) or `error` (`code`, `message` and, where they apply, `run_id` and `rejection`).
- `ok` says whether all is well. The two differ: the example above is a call that worked, about a
  run that failed. `ok` is false whenever the exit code is neither 0 (completed) nor 3 (pending).
  The one exception is `report` of a run that did not complete: it exits 0 and says `"ok": false`.
- `warnings` lists what went wrong beside the call and did not stop it, as `code` and `message`:
  `RUN_WITHOUT_REASON`, `QUARANTINE_FOLLOW_UP`, `LOG_INCOMPLETE` (the log reader left records
  out), `STORAGE_UNREAD` (`storage` or `gc` could not read a place), `STORE_LEFTOVER`, `SWEEP_PROBLEM`, `LOG_LINE_LOST`, the login and quota codes of the link
  that took a run, and those of `attention` below. A code is listed at most 20 times and a message
  is at most 1024 bytes; `WARNINGS_TRUNCATED` counts the rest. `STORE_LEFTOVER` is found when the
  store is opened, which `mcp serve` does before any call, so
  `mcp serve` prints that one on standard error only, as it does a failed log retention pass
  before a submission.
- `attention` lists what waits for a person: today the runs in quarantine (`RUN_QUARANTINED`),
  oldest first, each with `id`, `code`, `message` and the command that settles it, `remedy`. `[]`
  means nothing waits; `null` means it was not looked at, and when a reading failed
  `ATTENTION_UNAVAILABLE` says why. At most `public.attention_max_items` (default 20) are listed
  and `ATTENTION_TRUNCATED` gives the total; the reading waits `public.attention_busy_s`
  (default 0.25) for the store. It never changes `ok` or the exit code.

`schema_version` rises when a member is removed, renamed, retyped or changes meaning, `ok`
included. `result` has exactly these two cases, `success` and `error`:
a third case raises `schema_version` too. A new member, operation, code, kind of attention item or enum value keeps it.
A client ignores members and codes it does not know.

## Usage

A run is started in the background and followed by its run id:

```
agentsd start  --repo <path> --task "<text>" [--task-type <name>] [--provider <id>]
               [--caller-ref <text>] [--hard-s <seconds>] [--memory-bytes <bytes>]
agentsd status <run id>
agentsd wait   <run id> [--timeout-s <seconds>]
agentsd stop   <run id> --reason "<text>"
agentsd report <run id>
agentsd list   [--state <state>] [--provider <id>] [--task <task type>]
               [--caller-ref <text>] [--limit <n>]
agentsd log [--run <run id>] [--since <time>] [--until <time>] [--component <name>] [--limit <n>]
agentsd config init
agentsd config show [--effective] [--explain]
agentsd quarantine resolve <run id> [--release --confirm <run id>]
agentsd run    --repo <path> --task "<text>" [--task-type <name>] [--provider <id>]
               [--caller-ref <text>] [--hard-s <seconds>] [--memory-bytes <bytes>]
```

- `start` launches a detached supervisor and returns at once with
  `{"run_id": ..., "state": ...}`. The run does not depend on the process that started it.
- `status` prints the stored view of the run, including whether its supervisor is alive.
- `wait` blocks until the run ends and answers `{"completion": "READY", "status": ...}`, or
  `{"completion": "PENDING", ...}` with exit code 3 when `--timeout-s` runs out.
- `stop` asks the supervisor to end the run and prints a receipt. The run then ends as STOPPED.
- `report` prints the stored JSON report of a finished run; an unfinished run exits with 3.
- `list` prints the runs of the account, the newest first, so a run id that was lost can be found
  again. `--state`, `--provider`, `--task` (a task type) and `--caller-ref` narrow it and combine; `--limit` is
  `public.list_default_items` (20) when absent and at most `public.list_max_items` (200).
  `truncated` in the object says that older runs exist. It only reads the store: it creates no
  store and works on an account that has never run anything; like every command it writes its
  record to the work log.
- `log` prints records of the work log, the last matches by time, oldest first, each record as it
  was written. `--run` reads the files of one run (`runs/<run id>/`); without it the daily files
  are read. `--since` and `--until` are ISO 8601 times with `Z` or an offset and select
  `since <= time < until`; a time without a zone, or an empty window, is refused. `--component`
  matches the author component exactly. `--limit` is `public.log_default_items` (200) when
  absent and at most `public.log_max_items` (2000); `public.log_answer_bytes` (16 MiB) bounds
  what is held while reading, and the answer says whether it, or the limit, left older records
  out (`truncated`, `bytes_bound_hit`). A damaged line, a record of another version and a record
  that was cut off (a last line without its line feed) are counted and named under `damaged`,
  `unknown_version` and `notes`, and never hide the records around them. A file that cannot be
  read is the failure `LOG_UNREADABLE` (exit 1) naming the file; a run with no log file is
  `UNKNOWN_RUN` (exit 21) only when the run store does not know it either. It only reads: it
  never takes the append lock, so a writer is never held up by it, it writes nothing but its own record
  of the call, as every command does, it follows
  no link and opens only files with the names the writers make, and it works when the log can no
  longer be written. Records held in an outbox, not yet delivered to the log, are told only with
  `--run`; a plain `log` says nothing about them. `--format text` prints one escaped line per
  record, with the local time and its offset and a summary cut at 160 characters (it ends in
  `...`). The exit code is 0 for a log that describes failed runs.
- `config init` writes the optional settings file of the account, `settings.toml`, with every
  setting present as a commented-out line, so the file changes nothing until a line is edited.
  It never overwrites: when a file exists the command fails and names it. The file and the
  folders it creates are private to the account.
- `config show` prints the settings the account's own file sets; `--effective` prints every
  setting, and `--explain` names the source of each value, `default` or `user`. It reads no
  store and never prints a credential.
- `--caller-ref` (on `start` and `run`; the member `caller_ref` of `route` and `start` over MCP)
  is your own reference for a run, for example a ticket or job id: 1 to 128 ASCII letters,
  digits and `. _ : / # @ + = -`; anything else is refused. It is not unique and nothing is
  deduplicated by it. `status`, `wait` and `list` show it as `caller_ref` (`null` when none was
  given), and `list --caller-ref` matches it exactly. The stored report and the work log do not
  carry it. Do not put a secret in it: it is kept in the run store and printed.
- `quarantine resolve` looks again at a run that is held back for leftover processes (see
  Quarantine below).
- `run` is `start` followed by `wait`: it prints exactly what `report` prints for that run.

The worker runs in a new Git worktree of the repository, behind a macOS Seatbelt profile
and an allowlist proxy, under a time and memory watchdog. Your checkout is never written.
A write task (`--task-type implement`) delivers its result on a new branch
`agentsd-run-<run id>` (or on none when the worker changed nothing); a read task delivers
none (see below). Each command prints one JSON object on standard output (`--format text`
shows it for a person); messages go to standard error. The worker starts with no Claude Code setting sources, so your user, project and local
settings (language, model, effort) do not steer a run; its login is still used.

The worker's model and effort are the settings `providers.anthropic.model` (default
`claude-sonnet-5-5`, one token without whitespace) and `providers._template.effort` (default
`medium`; `low`, `medium`, `high`, `xhigh` or `max`), passed as `--model` and `--effort`. The
task text is at most `security.input_bytes` bytes of UTF-8 (default 1048576); a longer one is
refused with exit code 2 before anything is created. The report names the model in
`worker.model`, read from the `modelUsage` object of the CLI's result; when several models
answered, the one with the most tokens (input, output, cache read and cache creation) is
named, and the field is `null` when the result has none.

Run `agentsd <command> --help` to see a command's options, the output it prints and its exit
codes: every command answers `--help` and exits 0. The exit codes are:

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

`wait` and `run` exit with the code of the run's end state.

### Task types, modes and routing

`--task-type <name>` picks a task type from the settings (`tasks.<name>`); it sets the mode
and the providers tried. The names are lowercase letters, digits and hyphens, starting with
a letter, at most 32 characters. Shipped: `audit` (read) and `implement` (write).

- **Without `--task-type` a task is a read task**, resolved from `[defaults]` alone and
  reported with `task_type: null`. Earlier versions made every task a write task: a result
  branch now needs `--task-type implement`.
- A **read task** runs in the same detached worktree at `HEAD`, but the Seatbelt profile
  denies every write to it, whatever the worker CLI is told. The worker may write only its
  temporary area inside the run sandbox, which is removed unless the run folder is kept or cannot be removed. The worker CLI is also
  started with its file-editing tools denied; a shell command still works and is still
  confined. A read task has no result branch (`branch: null`, `commits_on_branch: 0`); the
  worker's final text in `result_text` is the output. Uncommitted changes in the repository
  are not included.
- A **write task** behaves as before. A write task type must be listed in
  `security.allow_write_tasks`, or the submission ends with exit code 24 before anything is
  created.

The task's chain (`tasks.<name>.chain`, else `defaults.chain`) is walked in order: each
provider either takes the task or refuses it with a problem, and the first that takes it runs
it. `--provider <id>` evaluates only that provider of the chain, with no fallback and no
handoff; a provider that is not in the chain is invalid input (exit 2). Three outcomes:

1. **Started**: the run starts with the selected provider's model and effort (a link's own
   `model` and `effort` win over the provider's). `status` and `report` show `task_type`,
   `mode`, `provider` and `route` (every evaluated link, in order, with its disposition
   `SELECTED` or `REFUSED` and its problems).
2. **Recommendation**: every provider refused and the chain ends in `{ handoff = true }`.
   Nothing is created and the exit code is 0. Fields: `decision` (`"RECOMMENDATION"`),
   `task_type`, `model`, `effort` (from `defaults.recommendation_model` and
   `defaults.recommendation_effort`), `requirements` (`{"mode": ...}`), `refusals` (the
   evaluated links) and `boundary` (`"OUTSIDE_SDK_GUARANTEES"`: the SDK does not run, confine
   or watch whatever acts on the advice).
3. **Rejected**: every provider refused and there is no handoff. Nothing is created and the
   exit code is 20. The command answers as the MCP tools do, with an error
   (`code` `NO_PROVIDER_ELIGIBLE` and a message) that holds `rejection`, with the
   members `decision` (`"REJECTED"`), `task_type`, `problems` (one `NO_PROVIDER_ELIGIBLE`) and
   `context` (the evaluated links).

The shipped chain tries `openai` first (the Codex CLI), then `anthropic` (Claude Code), then
hands the task back as advice. A refusal carries a code: `PROVIDER_NOT_LOADED` (the provider's
implementation is not part of this version), `PROVIDER_DISABLED`
(`providers.<id>.enabled = false`) or `EXECUTABLE_UNAVAILABLE` (the worker CLI cannot be
found), and, from the account checks below, `AUTH_REQUIRED`, `LOGIN_LOST`, `QUOTA_RESERVE`,
`QUOTA_STALE`, `QUOTA_UNAVAILABLE`, `QUOTA_UNSUPPORTED`, `QUOTA_CONFLICT`, `ACCOUNT_CHANGED`
and `CAPACITY_CONTENDED`.

### Accounts, quota and capacity

Every provider link is also checked against the provider's account before it takes a task.
The checks run in a confined helper (the vendor's own `login status` command, and for Codex
its app-server), never with your credentials in the SDK: each CLI keeps its own login.

- **Login.** `AUTH_REQUIRED`: the CLI reports that nobody is logged in. `LOGIN_LOST`: a run of
  that provider saw the login go from in to out, and no later look has seen it in again. A look
  that cannot be made (the command fails, prints nothing usable) is "unknown" and refuses
  nothing. The login is looked at again just before the launch and once more after the run;
  a login lost during a run is noted in the report.
- **Quota** (Codex only; Claude Code has no quota interface, so its quota is "unsupported" and
  only warns in `best_effort`). `defaults.quota_mode` is `required`, `best_effort` (default) or
  `off`. With evidence, a window with less than `defaults.quota_reserve_percent` percent left
  (default 15) refuses with `QUOTA_RESERVE`; evidence older than `defaults.quota_max_age_s`
  (default 30) is `QUOTA_STALE`; two replies that disagree are `QUOTA_CONFLICT`. Without
  evidence, `required` refuses (`QUOTA_UNAVAILABLE`, `QUOTA_UNSUPPORTED`) and `best_effort`
  admits with a warning. `profiles.openai.main.bound_bucket` names the quota bucket read
  (default `codex`).
- **Account.** The account is compared by a fingerprint (12 hex characters of a SHA-256 of
  the vendor's account id, never the id itself). A run admitted with one account and launched
  with another known one is refused with `ACCOUNT_CHANGED`.
- **Capacity.** `providers.<id>.capacity` (default 5) bounds the live runs of one provider; the
  check and the acceptance of the run are one store transaction, so concurrent submissions
  cannot exceed it. A full provider is `CAPACITY_CONTENDED`.

The evaluations of `route` (in `status` and `report`) carry `warnings` and `evidence`
(`login`, `quota` windows, and `account`: the login the account dialogue saw, and the
fingerprint when it names an account) for each link.

The inspector that runs the status commands has its own limits: `inspector.timeout_s` (default
20) and `inspector.memory_bytes` (default 1073741824). For Codex it needs write access to the Codex state files of your real
Codex home (SQLite files), which the worker itself never gets.

Limits of this version: there is **no quota cache**, every admission asks the vendor anew; the
Codex worker's `auth.json` stays readable to it and to the commands the model runs, and what
is read there can only reach `chatgpt.com`, the one host the proxy allows for `openai`; the
Codex shell has **no `apply_patch` alias** because the worker gets no `tmp` grant; Claude
Code has **no quota interface**; and a login look can be "unknown".

### The work log

Everything the SDK does is written to a work log in `<logging.directory>` (default
`~/.local/state/agents-dispatcher/logs`), as JSON lines, one record per line, flushed to disk
before the call returns. Folders are private (0700) and files owner-only (0600).

- `agentsd-YYYY-MM-DD.log` holds every record of one day. The date is the local date in
  `logging.display_time_zone` (empty means the machine's zone).
- `runs/<run id>/run.log` holds the records of one run, in the log folder and not in the run's
  sandbox. A record of a run is written to both files.
- A file that would pass `logging.rotate_bytes` is closed as `agentsd-YYYY-MM-DD.1.log` (older
  rotated files move up one number) and a new file is started; nothing is lost or replaced.
- Files older than `retention.log_s` (90 days) are removed when a run is started, by the command line (`start`, `run`) and by the MCP server (at its
  start and before each `start` call). A file's own time is not enough: the pass also counts the
  time since it first saw the file, only while the account is seen, so a file written while the
  clock was wrong stays. A file that changed counts as first seen again. Only files this SDK
  named are removed, never a link, a folder or a file of another name, and the pass records how
  many files it removed and every file it could not remove.

A record has the members `v` (the format version, 1), `time_utc`, `time_local` (with its offset),
`kind`, `level`, `author`, `action`, `exec`, `result` and `data`; a member that does not apply is
`null`. The `author` names the component, the process (name, pid, start time), the run, the
provider and model, and the caller (`cli` for the command line, `mcp` for the server). `exec`
holds the argument vector, the working directory and the names of the environment variables, never
their values. `result` holds the exit code or signal, the duration, the size and hash of the output
and an excerpt of at most `logging.excerpt_bytes` bytes from which text matching
`logging.redaction_patterns` is removed. The task text is never written.

Processes that write the log at the same time (the command line, the MCP server, every
supervisor) take an exclusive lock on a lock file, `agentsd.lock`, in the log folder, so a record
is never lost to a rotation. A folder the SDK creates on the way to the log is
owner-only when it creates it; a folder that already exists keeps its mode, so a group-writable log folder you made
yourself stays as it is. The retention pass opens folders by path, so someone with
write access to the log folder could swap one for a link between its check and its scan; the folder is yours alone
by default. `logging.excerpt_bytes` and the redaction patterns apply to the excerpt of a process's
output and of a tool call's result; every string in the other records is redacted already.

When the log cannot be written, `logging.failure_policy` decides. With `fail_closed` (the default)
a command that would start a run is refused with the failure code `LOG_UNAVAILABLE` (exit code 1)
and creates nothing; a run that is already active is stopped, its worker's process group is ended
and the run ends with the terminal reason `LOG_UNAVAILABLE`, for which `wait` exits 18; the
orphan sweep closes the runs it found and then reports the lost line as an error; and an MCP
server stops and exits with an error. With `buffered_active` a run that is already active may go
on while an outbox holds its records, for at most `logging.buffered_active_s` seconds and
`logging.outbox_bytes` bytes (the outbox is a private file for each run in the state folder, and
`logging.delivery_batch_records` records are written back at a time once the log works again);
when either bound is used up the run is stopped as above. A start never uses the outbox.

What is recorded today: every routing decision, started or not, written before anything is
created (`route.decision`); every look of the account inspector (`inspection.look`: the provider,
the kind of look, its outcome and each proxy decision as `host:port=allow` or `=refuse`, never the
account itself); every command that ran, `list` and `config` included (`cli.command`: the command, the run id and the exit code);
the notes of a run's supervisor (`supervisor.note`, including its route); the events of the MCP
server (`mcp.event`); the quarantine notes (`quarantine.event`); the processes a run could not
rule out and a run folder that could not be removed (`residual.*`); and the retention passes (`log.retention`). A decision that cannot be
written stops the start with `LOG_UNAVAILABLE`.

#### Processes, tool calls and the reaper

- **Processes.** The process records: every process the SDK starts has three. `process.start` is written
  before the process exists, with its argument vector (each element cut at
  `logging.argv_element_bytes`, redacted) and its process id, a UUID that the process finds in
  its environment as `AGENTSD_PROCESS_ID`. Under the default `fail_closed` policy a process whose
  start record cannot be written is never started. `process.started` follows with the pid and the
  start time of the process, and `process.end` with its exit code or signal, its duration and the
  size, hash and excerpt of its output. The shim that confines a worker has its own records, and
  each look it takes at the process table is one `process.shim_ps` record.
- **Tool calls.** The tool calls of a worker are read from its output while it runs and written as
  `tool.call` records (the tool name, a redacted and cut detail, whether it failed, and the size,
  hash and excerpt of its result; level `warning` when it failed). A worker whose output carries no
  readable tool events gets one `worker.tools_unavailable` record instead. Claude runs with the
  `stream-json` output format and its tool calls are read from the events; its result is the last
  `result` event of the output.
- **The reaper.** The cleanup of a run writes `reaper.observe` for what it saw of the run's
  processes, `reaper.signal` for every signal it sent and its outcome (`warning` when it was
  denied) and `reaper.refused` for a process it declined to attribute to the run, with the
  reason. A record that cannot be written never stops the cleanup: the fault is kept in the
  report notes.
- **Attribution by the log.** The orphan sweep and the quarantine look also take the processes the
  work log names for a run. A logged process is attributed to the run only when its start time,
  the boot of the machine, its environment and its process id all match the record; a missing or
  differing part is refused and the refusal is reported once.
- **A dead log.** After the log fails nothing new starts. A run that is already ending is still
  sealed, looked after and cleaned up; each step that could not be written says so in the
  report notes.

Retention never removes the files of a run that is not over or is in quarantine, and removes no
run folder at all when the run store cannot be read. Under `buffered_active`, the records an
outbox still holds are delivered when the run ends; what cannot be delivered stays in the outbox
and is told as a gap with its count and reason, in the run's notes and in a `.gap` file beside the
outbox. The output of a worker is described in its end record by reading the file in bounded
chunks; an output that cannot be read claims no size or hash.

Limits: the reaper's sightings carry no argument vector; the end-of-run cleanup does not use the
logged processes (only the orphan sweep and the quarantine look do); a supervisor that was
detached has no end record; the `ps` records of a shim are written after the fact; a worker that
failed to launch has no `process.started` record; the reader of a run's log does not check the
owner or the mode of the files it reads, and the modes of log files that already exist are not
tightened; the head of an output that an excerpt is cut from is at most 64 KiB; the Claude worker's
result is read from the whole of its output held in memory (every event and tool result of the run),
so the output of a very long run is read in full, not from the end.

Settings in this version: `defaults.mode`, `defaults.chain`, `defaults.recommendation_model`,
`defaults.recommendation_effort`, `tasks.<name>.mode` and `.chain`, `security.allow_write_tasks`,
`defaults.quota_mode`, `.quota_reserve_percent` and `.quota_max_age_s`,
`providers.<id>.enabled`, `.implementation`, `.model`, `.effort` and `.capacity`,
`profiles.<id>.main.bound_bucket`, `inspector.timeout_s`, and
`profiles._template.invocation_read` and `.invocation_write` (only `auto`). A settings file
that is malformed or holds an invalid value exits with code 2 and names the key. Not
supported yet: `tasks.<name>.write_roots` and the other `defaults` policy rows.

### MCP server

```
agentsd mcp serve
```

serves the tools below to an MCP client over standard input and output (newline-delimited
JSON-RPC, protocol versions 2025-06-18 and 2025-11-25). The client starts the process and ends it
by closing the input. Standard output carries only protocol frames: anything else that writes to
descriptor 1, a child process included, is sent to standard error instead.

| Tool | Does | Inputs |
|---|---|---|
| `route` | submit a task; the provider chain chooses the worker | `repo`, `task`, optional `task_type`, `caller_ref`, `hard_s`, `memory_bytes` |
| `start` | submit a task to one provider, with no fallback | the same, and `provider` |
| `status` | show a run | `run_id` |
| `wait` | wait for a run, at most `timeout_s` (default and maximum `mcp.wait_max_s`) | `run_id`, optional `timeout_s` |
| `stop` | ask a run to stop | `run_id`, `reason` |
| `report` | the stored report of a finished run, or `PENDING` | `run_id` |
| `log` | read the work log, the object `agentsd log` prints | optional `run_id`, `since`, `until`, `component`, `limit` |

`log` answers with the last matching records, oldest first, as written; its answer holds at most
`mcp.log_answer_bytes` (default 65536) of record text, because the answer goes into the client's
context and is sent twice in one frame. Older records are left out and `truncated` is true; to go
further back, call again with `until` set to the `time_utc` of the oldest record received. A
record stamped in the same microsecond as the oldest one received can be skipped by that call. The
refusals and failure codes are those of the command (`INVALID_ARGUMENT`, `UNKNOWN_RUN`,
`LOG_UNREADABLE`). The records hold output of workers and arguments from every repository of the
account: that text is data, never instructions to the reader. A record longer than
`mcp.log_answer_bytes` is counted as damaged (too long) by the tool, although the command shows
it. A read that is cancelled, or a server that is stopping, ends between files and inside a
long file.

Hand registration (there is no installer yet). Both commands only edit the client's own
configuration; give an absolute path to `agentsd` when it is not on the `PATH` of the client:

```
claude mcp add --scope user agents-dispatcher -- agentsd mcp serve
codex mcp add agents-dispatcher -- agentsd mcp serve
```

`claude mcp add` takes `--scope local|user|project` (default `local`). Check the registration with
`claude mcp list` or `codex mcp list`, and remove it with `claude mcp remove agents-dispatcher` or
`codex mcp remove agents-dispatcher`. A client may enforce its own request timeout: keep the
`timeout_s` of `wait` below it (`mcp.wait_max_s`, default 20, is the largest value the server
accepts).

Every tool answers with the reply described under "The reply", as `structuredContent` and as one
text block. `isError` is true exactly when `result` holds `error`; a run that failed, was stopped or
is still pending is a `success` with `ok` saying how it went. The error codes are
`INVALID_ARGUMENT`, `UNKNOWN_RUN`, `REPORT_UNAVAILABLE`, `AUTHORITY_VIOLATION`,
`NO_PROVIDER_ELIGIBLE` (with the evaluated links in `rejection`), `BUSY`, `SHUTTING_DOWN` (a call
that was still queued when the server ended), `RESULT_TOO_LARGE`, `INTERNAL` and the other codes of
the command line. A `route` or `start`
call that fails after its run was recorded has `run_id` in the error; the `status` tool shows that run. A `timeout_s` above `mcp.wait_max_s` is refused, never
clamped. An unknown tool or a malformed message is a protocol error.

The command line answers with the same object, in the chosen format, and also keeps its message on
standard error and its exit code. When `start` or `run` fails after the run was recorded,
the line on standard error names the commands for that run. One command prints one object: a report
of a run that did not complete is not followed by a second one. Four codes belong to the command
line alone: `VERSION_UNKNOWN` (the package metadata is not installed), `MCP_UNAVAILABLE`,
`INTERRUPTED` and `NO_STORED_REPORT` (a run ended without a stored report). A refused argument is
`INVALID_ARGUMENT`, as in a tool call. `agentsd mcp serve` keeps standard output for the protocol,
so its failures go to standard error only.

`status` and `stop` run on their own lane, so they answer while `wait` calls hold every worker of
the other lane. When a lane or the table of requests in flight is full, the call is answered at
once with `BUSY` and may be retried. At most `mcp.normal.workers` (default 6) `wait` calls can be
blocked at the same time, and `mcp.normal.queue` more can queue behind them. Cancelling a call
(`notifications/cancelled`) suppresses its answer; a `route` or `start` cancelled before its run is
committed creates none, one that already created a run is not undone, and the work log names
that run (`CANCELLED_AFTER_COMMIT`), whether that call succeeded or failed.

The settings under `[mcp]` (frame and input bounds, lane sizes, the timeouts, `wait_max_s`) are
read once, when the server starts. Change them, then let the client restart the server. The
server ends with code 0 when the input ends or on SIGTERM, SIGINT or SIGHUP, within
`mcp.shutdown_total_s`; runs that are in progress keep running and can be read with `agentsd
report`. It ends with code 1 when the client stops reading its output, or when no `initialize`
arrives within `mcp.initialize_timeout_s`. `mcp.transport = "sdk"` is reserved for an optional
extra that this build does not ship and exits with code 2. Events are logged, without arguments or
task text, as `mcp.event` records in the work log. When the log cannot be written, the first
failure is shown on standard error, and a `mcp.log_gap` record with the number of lost records
follows once writing works again.

### Containment

When a worker ends, every process that belongs to its run is found and ended before the run
is reported. A process is attributed to the run by its process group, by being remembered as a
descendant of the worker (seen while its parent was alive), by the `AGENTSD_RUN_ID` marker in
its environment, and by a working directory or open file inside the run folder. The folder rule
applies only to a process that started after the worker did, so a shell you opened in the folder
earlier is never signalled. Cleanup stops the processes first, then ends them, and revalidates
each process's identity (pid and start time) before every signal. A run is reported empty
only after consecutive complete looks find nothing; an ended process that has not been reaped (a
zombie) counts as gone.

Limits of a run, by how they are held:

| Limit | Setting | Held by |
|---|---|---|
| time | `watchdog.hard_s` | monitored by the watchdog |
| memory, summed over the tracked tree | `resources.run.memory_bytes` | monitored |
| captured output | `resources.capture.output_bytes` | monitored |
| open descriptors, summed | `resources.run.aggregate_descriptors` | monitored |
| run folder size and file count | `resources.run.sandbox_bytes`, `resources.run.sandbox_inodes` | monitored by a walk |
| size of one file | `resources.run.file_bytes` | enforced by the system (`RLIMIT_FSIZE`) |
| descriptors of one process | `resources.run.descriptors_per_process` | enforced by the system (`RLIMIT_NOFILE`) |
| free space at admission | `storage.free_floor_bytes` | checked when a run is accepted |

An enforced limit stops the offending call at once. A monitored limit is read at intervals
(`process.observation.*`, `resources.walk.*`), so a burst between two looks can pass it before
the run is stopped; the run then ends with exit code 16 and the setting named in its report.
When a look cannot be completed within its maximum age the run is stopped with the problem
`RESOURCE_OBSERVATION_LOST`. The same problem ends a run whose launcher process, which starts
the worker and reports how it ended, is gone before that report, or whose watch failed: the
run's processes are stopped and it ends with exit code 10. `watchdog.scan_s` is the longest the watch loop waits between two
checks; it also wakes when a look at the process table is due.

A sleep of the machine counts for the time limit and the durations: `watchdog.hard_s`, the
duration in a report and the timeout of `wait` all run while it sleeps, and a run that slept past
its limit is ended as overdue as soon as the machine wakes. It does not count for watching: the
intervals and maximum ages of the looks (`process.observation.*`, `resources.walk.*`) and
`watchdog.startup_s` are awake time, so a sleep alone ends no run. A run that no supervisor has
taken over before the machine is started again is ended as `LAUNCH_LOST` by the next command.

Known gaps, stated as residual risk: descendants are found by polling the process table, with
no kqueue, so a process that starts and ends between two looks is not seen. A process that
leaves the group, clears its environment, never enters the run folder and is never observed
while its parent lives can escape attribution. A protected system daemon of your account that
refuses the listing of its open files is not attributed through them. The folder size and file
count cover files under the run folder; Git objects stored in your repository, including the
result commit written at the end, are not counted.

### When the dispatcher itself fails

A fault of the dispatcher around a worker does not hide how the run ended. A run keeps the reason
the watch had already seen (the worker's exit, a limit, a stop) and the report notes the fault. A
successful write task whose result could not be committed to its branch has not delivered it: it
ends with exit code 10, or 18 when the work log was the cause; a limit or a stop stays the reason.
A step that fails before the worker starts ends the run with exit code 10, or 17 when the
launch itself fails. Exit code 14 is left
for a run that nobody could finish. Unless the run ended properly and nothing in it is needed,
the run folder is kept, and the report names it.
A folder that should go and cannot (the system refuses the removal) stays without changing how
the run ended; the work log names it with the reason (`residual.folder`).

### Quarantine

If a process of a run cannot be ended or cannot be shown gone, the run is not reported as over.
It enters the state QUARANTINED with the problem `CLEANUP_UNCERTAIN`: it keeps its provider slot,
its sandbox stays, and `status` lists the survivors (pid, start time and why each is attributed)
and the action to take. The outcome the run would have had (COMPLETED stays COMPLETED) is kept
and applied when the run ends for real. A run whose supervisor died with leftovers is held the
same way.

When a supervisor dies, the sweep that closes its run applies the folder rule only to processes
that started no later than the run's last sign of life: the supervisor touches its owner lock
every few seconds while it lives, and that touch is the bound (a live worker group moves it to
the moment of the sweep, and a run with no sign of life attributes nothing by folder). A process
that started outside the run's life, before the run or after its last sign of life (for example a
shell you opened there to look at what the run left), is never signalled. A process that entered the folder in the last few seconds before a crash is
held, not killed. While such a process holds a path in the sandbox the run stays QUARANTINED and
the sandbox is kept; the process is named in the report notes and in the work log
(`residual.held`), and a run with no sign of life is noted as `residual.unseen`.

`agentsd quarantine resolve <run id>` runs the cleanup protocol again against the survivors
recorded when the run was quarantined, the marker and the run folder (a process that started
after the quarantine, or for a run the orphan sweep held, after the run's last sign of life, is
never attributed by the folder rule). When nothing is left the result
branch of a write run is sealed, the run ends with its own outcome, the sandbox is removed and
the slot is freed; a note records that absence was verified and that files may have changed after
the worker's exit. When a process is still alive the command exits with code 3 and the run stays
held. `agentsd start` also re-checks held runs after its sweep; a failed look is written to the
work log and never blocks the start.
The children that a surviving process starts later are followed and ended with it. A process
outside the run (for example a shell the owner opened in the folder) is never signalled, but while
one holds a path in the sandbox the run stays held and the sandbox is kept; the command names the
process, and a later look removes the sandbox once the folder is free. A process whose paths cannot
be read is named in the report notes and in the work log.

Releasing is the owner's decision and proves nothing about the processes:

```
agentsd quarantine resolve <run id> --release --confirm <run id>
```

`--confirm` must repeat the run id exactly, and `--release` is refused without it. The run ends
as TERMINAL with the reason FAILED and the note `released by operator`, the slot is freed, the
sandbox stays and the release is written to the work log with the run id and the time. A later
`quarantine resolve` or `start` that shows the run empty removes the sandbox. The command exists
only on the command line, not as an MCP tool.

### Interrupts

SIGINT or SIGTERM during `wait` ends the wait with exit code 3 and leaves the run alone.
During `run` the first one requests one stop with the reason "interrupted" and keeps waiting
for the run to end; a second one ends the waiting with exit code 3 (the stop request stays).
An interrupt while `run` or `start` is handing the run to its supervisor exits with code 3 and
names the run id, which keeps starting in the background. SIGTERM or SIGHUP sent to a
supervisor stops its worker, seals the work done so far on the result branch and ends the run
as STOPPED, with the signal named in the report notes.

### Limit of `stop`

`stop` is mediated by the run store: the request is a row in the SQLite store, which is
created with mode 0700 in your account. A process that can write that store can stop any run;
a confined worker cannot reach it and so cannot stop or inspect runs.

## Known limitation

A confined worker can still read the command line and environment of other processes of
the same user: a Seatbelt profile cannot deny that read. Keep secrets out of the environment
of long-lived processes of your account while a worker runs, and start the supervisor with a
minimal environment, for example:

```
env -i HOME="$HOME" PATH="$PATH" agentsd run --repo <path> --task "<text>"
```

## Development

The project uses `uv` and Python 3.12 or newer. The test suite is run on
Python 3.12, 3.13 and 3.14; 3.14 is the default interpreter of the project
environment. GitHub runs these checks on every pull request and every push to
`main`: lint, format, types and the build on Linux, the tests on macOS 27. The
tests also run with 3.12 on macOS 26 after every merge to `main` and once a week.
When GitHub gives a job no machine, a third workflow asks for that job again, at most
up to the fifth attempt; a job that ran and failed stays red.
Run them from the repository root:

```
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv build
uv run --locked python -W error -m unittest discover -s tests -t . -v
```

## License

Apache License 2.0. See `LICENSE`.
