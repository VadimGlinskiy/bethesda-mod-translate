# Worker Protocol (`contracts/worker`, v1.0)

Transport: **JSON Lines (UTF-8)** over `stdin` / `stdout`.
Diagnostics: **`stderr` only** (never print logs to `stdout`; never log secrets or full translations).

This interface is for direct JSON Lines clients. For agent tools use [MCP](mcp_tools.md) and `mcp --stdio` instead. Launch with the absolute path to your copy of the engine:
```powershell
python "D:\Tools\bethesda-mod-translate\bethesda_translate.py" worker --stdio
# or portable EXE:
& "D:\Tools\bethesda-translate\bethesda-translate.exe" worker --stdio
```

## Request
```json
{"request_id": "req-1", "method": "engine.info", "params": {"protocol_version": "1.0"}}
```
- `MAX_LINE_BYTES`: `8 MiB`
- `request_id`: caller correlation ID (separate from repeatable `op_id`)

## Response
```json
{"request_id": "req-1", "ok": true, "session_id": "...", "generation": 1, "result": {}}
```
On error (worker stays alive for subsequent requests):
```json
{"request_id": "req-1", "ok": false, "error": {"code": "bad_request|not_found|conflict|incompatible_version|internal_error", "message": "..."}}
```

## Methods (v1.0)
- `engine.info` — protocol version, engine mode, supported games, capabilities.
- `health` — liveness, PID, active project generation, pause/cancel state.
- `project.inspect` — strictly read-only inspection (`work_dir`, optional `xml_path`, `game`).
- `project.discover` — read-only latest-work selection by game, logical source name, numeric revision suffix, and recorded update ancestry (`game`, `source_path`, `source_kind`, optional `work_root`). Ambiguous results include candidates without selecting one.
- `project.open` — opens one active project on this session (`work_dir`, optional `xml_path`, `game`, `read_only`).
- `project.start` — prepare and open a project with an optional `only` filter.
- `estimate` / `update.preview` — estimate scope or compare an export with previous work.
- `project.close` — closes active project and invalidates previous `generation`.
- `progress` — read-only status of the active project.
- `doctor` — read-only environment/BDD/manifest health check.
- `glossary.lookup` — query the open project or BDD. Pass `mode="auto"` for routine searches. See [lookup modes](mcp_tools.md#lookup-and-task-compatibility).
- `glossary.review` / `review.items` — review glossary decisions and project issues.
- `repair.stale_temp` — preview interrupted temporary files by default. Removal requires an explicit `dry_run=false` on a writable project.
- `task.next` — delegates to in-process queue/CLI (`pack_scenes`, `inline`, `worker`).
- `task.submit` — delegates to in-process submission (`task_id`, `response_path` / `response`, `op_id`, `next`). Worker clients can request `compact_ack=true` for a shorter acknowledgement.
- `operation.status` — recover the outcome by `op_id` before retrying a submission.
- `verify.output` — check output chunks and the assembled XML.
- `finalize` — delegates to in-process finalize (`xml_path`, `output_path`, `dry_run`, `allow_partial`).
- `plugin.inspect` — read-only binary inspection through the configured Rust core (`game`, `plugin_path`).
- `plugin.start` — extract plugin fields to a guarded EET projection, create/resume the normal BMT work project, and open it (`game`, `plugin_path`, `work_dir`, explicit `encoding`, optional `only`, `localized_tables`).
- `plugin.migrate.xml` — attach an existing XML work project to a binary source with a hash-bound, one-to-one row map. Only exact source-text matches may carry translations (`game`, `plugin_path`, `work_dir`, explicit `encoding`, optional `localized_tables`).
- `update.apply` — create or resume a new XML work revision while preserving the previous work folder and carrying only validated unchanged translations (`game`, `xml_path`, `previous_work`, optional `new_work_dir`, optional `only`).
- `plugin.finalize` — assemble approved BMT translations into a new plugin/table set and run exact core verification (`output_path`, optional `localized_outputs`).
- `plugin.verify` / `plugin.diff` — validate or compare binary outputs against a baseline and projection package.
- `plugin.update.preview` — read-only compare a new plugin version to an existing plugin project. It reports added, removed, changed and unchanged projection rows.
- `plugin.update.apply` — create a new work revision for the supplied plugin version. It transfers only approved translations accepted by the Rust remap rules, copies compatible glossary decisions, and records ambiguous translated matches in the new project's mandatory review log.
- `session.pause` / `session.resume` / `session.cancel` — safe-boundary session flags.

Plugin methods require a `bethesda-plugin-core` worker executable. Set `BETHESDA_PLUGIN_CORE_EXE` when it is not in the sibling core repository's `target/release` or `target/debug` directory. Project metadata binds the original plugin, package, XML projection and companion-table hashes. Queue issue and submission stop if any bound source changes.

## Temporary Category Filter (`only`)
Pass an optional non-empty array `only` (e.g. `["book"]`, `["book", "quest"]`) on `project.open`, `progress`, `task.next`, or `task.submit`.
- Never modifies `manifest.json`, `project_id`, or prepared chunks.
- `project.open` without `only` clears the session filter. Per-call `only` may only narrow the session scope.
- Error codes: `invalid_scope` (null/empty/unknown), `scope_not_prepared` (category missing from `manifest.only_kinds`), `scope_mismatch` (attempt to widen session scope), `active_task_scope_conflict` (active task belongs to a different category).
- When all requested categories finish while other categories remain, queue returns `state: "complete_partial"`, `stop_reason: "requested_scope_complete"`.
