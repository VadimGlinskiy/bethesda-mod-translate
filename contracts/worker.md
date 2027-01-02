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
- `progress` — read-only status of the active project, including policy blockers for the effective category scope.
- `doctor` — read-only environment/BDD/manifest health check.
- `glossary.lookup` — query the open project or BDD. Pass `mode="auto"` for routine searches. See [lookup modes](mcp_tools.md#lookup-and-task-compatibility).
- `glossary.review` / `review.items` — review glossary decisions, export/import project issues (`limit`, `offset` for export), and run scoped `action="audit_policy"` (`rule`, `enqueue`, `limit`, `only`) to flag/enqueue violations in already-accepted `out/*.json` rows without reopening DONE chunks.
- `repair.stale_temp` — preview interrupted temporary files by default. Removal requires an explicit `dry_run=false` on a writable project.
- `task.next` — delegates to in-process queue/CLI (`pack_scenes`, `inline`, `worker`, temporary `only`). Invalid accepted outputs are enqueued for scoped review and returned as `state="review_required"`.
- `task.submit` — delegates to in-process submission (`task_id`, `response_path` / `response`, `op_id`, `next`). Worker clients can request `compact_ack=true` for a shorter acknowledgement.
- `operation.status` — recover the outcome by `op_id` before retrying a submission.
- `verify.output` — check output chunks and the assembled XML.
- `finalize` — delegates to in-process finalize (`xml_path`, `output_path`, `dry_run`, `allow_partial`).
- `update.apply` — create or resume a new XML work revision while preserving the previous work folder and carrying only validated unchanged translations (`game`, `xml_path`, `previous_work`, optional `new_work_dir`, optional `only`).
- `session.pause` / `session.resume` / `session.cancel` — safe-boundary session flags.

## Temporary Category Filter (`only`)
Pass an optional non-empty array `only` (e.g. `["book"]`, `["book", "quest"]`) on `project.open`, `progress`, `task.next`, `task.submit`, or `review.items` policy audits.
- Never modifies `manifest.json`, `project_id`, or prepared chunks.
- `project.open` without `only` clears the session filter. Per-call `only` may only narrow the session scope.
- Error codes: `invalid_scope` (null/empty/unknown), `scope_not_prepared` (category missing from `manifest.only_kinds`), `scope_mismatch` (attempt to widen session scope), `active_task_scope_conflict` (active task belongs to a different category).
- When all requested categories finish while other categories remain, queue returns `state: "complete_partial"`, `stop_reason: "requested_scope_complete"`.
