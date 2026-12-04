# Claude Code output fixtures

Output of `claude auth status` (Claude Code 2.1.304 and later) captured on 2026-11-15 and reduced
to the keys the login probe reads (`loggedIn`) plus the account keys the real output also carries
(`email`, `orgId`, `orgName`), whose values are scrubbed placeholders. The real output has more
keys; the probe reads `loggedIn` only and never keeps the rest. Exit status: 0 logged in, 1 not.

| File | Command | What it shows |
|---|---|---|
| `auth_status_in.json` | `claude auth status` with a login | `loggedIn: true` next to account fields that must not be kept |
| `auth_status_out.json` | the same with an empty home | `loggedIn: false`, exit 1 |

| `stream_json_tools.jsonl` | synthetic, not captured | the documented `--output-format stream-json` event shape: an assistant message with a `tool_use` block, the user message with its `tool_result` (success, and a failure whose content is a list of text blocks), and the final `result` line. It exists to prove the tool-call parser. |
| `stream_json_live.jsonl` | one real run, 2026-12-04, Claude Code 2.1.304, read-only brief in a scratch repository: `claude -p --output-format stream-json --verbose` | the events of a run that used one shell command and answered `3`. Reduced to the members the SDK reads and scrubbed: removed were the paths, the session, message, request and event ids (replaced by placeholders), timestamps, the lists of tools, skills, plugins and slash commands in the first event, the usage and cost figures and timings, the summary events (one stub of the rate-limit and of the task-summary event stays so that events of other kinds are in the stream) and the account fields of the rate-limit event. `modelUsage` keeps its token counts. |
