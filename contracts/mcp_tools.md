# Compact MCP Tool Contracts (`contracts/mcp_tools.md`, WM-08)

One minimal toolset shared across all 6 Bethesda games (`game` is passed explicitly on `bmt_project_open` / `bmt_project_inspect`):

1. `bmt_engine_info` — handshake info, supported games, capabilities.
2. `bmt_project_inspect` — read-only discovery (`work_dir`, optional `xml_path`, `game`).
3. `bmt_project_open` — opens one active project on the session (`work_dir`, `xml_path`, `game`, `read_only`).
4. `bmt_project_close` — closes active project and invalidates previous `generation`.
5. `bmt_progress` — compact read-only progress snapshot (cached with external-change invalidation).
6. `bmt_doctor` — read-only diagnostics (`source_of_truth`, BDD status, stale `*.tmp` files).
7. `bmt_glossary_lookup` — bounded pointwise lookup (`query`, `limit<=50`), never dumps full glossary.
8. `bmt_task_next` — issues next task (`pack_scenes`, `inline`, `worker`).
9. `bmt_task_submit` — accepts inline `response` dict **or** `response_path`, supports `worker`, `op_id` (idempotent replay), and `next=true` (combined submit + next).
10. `bmt_operation_status` — recovers persisted outcome of `op_id` after disconnect.
11. `bmt_finalize` — pre-flight validated XML assembly (`xml_path`, `output_path`, `dry_run`).

## Error separation
- JSON-RPC protocol errors: `-32700` (parse), `-32600` (invalid request), `-32601` (method not found), `-32602` (unknown tool).
- Tool/domain errors: `result.isError: true` with JSON body `{"ok": false, "error": {"code": "...", "message": "..."}}`.
