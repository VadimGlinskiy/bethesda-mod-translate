# MCP Tool Contracts (`contracts/mcp_tools.md`)

One shared MCP toolset serves all six Bethesda games. Project tools receive the game profile explicitly.

## Current Tools (21)

1. `bmt_engine_info` — handshake info, supported games, `default_work_dir`, `existing_work_projects`, capabilities.
2. `bmt_project_inspect` — read-only discovery (`work_dir`, optional `xml_path`, `game`).
3. `bmt_work_discover` — read-only work selection by game, source kind, logical source name, exact source SHA-256, recorded update ancestry, and numeric revision suffix (`game`, `source_path`, `source_kind`, optional `work_root`). Exact source matches resume their matching project even when a higher revision exists. Ambiguous results include candidates and do not select one.
4. `bmt_project_open` — opens one active project on the session (`work_dir`, `xml_path`, `game`, `read_only`, optional temporary `only` filter array).
5. `bmt_project_start` — prepares/starts a project (supports optional `only` filter) and opens it (`game`, `work_dir`, `xml_path`, `only`, `read_only`).
6. `bmt_project_close` — closes active project and invalidates previous `generation`.
7. `bmt_progress` — read-only progress snapshot including per-category statuses (`complete`, `in_progress`, `pending`, `blocked_review`), optional temporary `only` summary, and scoped `policy_blockers`.
8. `bmt_doctor` — read-only engine diagnostics (`source_of_truth`, BDD status, stale `*.tmp` files).
9. `bmt_estimate` — read-only volume estimate for a mod XML without starting a project (`game`, `xml_path`).
10. `bmt_update_preview` — read-only diff preview of a new mod XML against a previous work directory (`game`, `xml_path`, `previous_work`).
11. `bmt_update` — create or resume a new XML work revision, carrying validated unchanged translations and glossary decisions from the previous work directory. Returns the new `target_work` and update report (`game`, `xml_path`, `previous_work`, optional `new_work_dir`, optional `only`).
12. `bmt_glossary_lookup` — bounded pointwise or batched (<= 20) lookup in glossary and/or official game BDD (`query`/`queries`, `source`: `glossary|bdd|all`, `mode`: `auto|exact|examples|full`, `limit<=50`).
13. `bmt_glossary_review` — inspect or approve/resolve glossary term or component decisions (`kind`, `action`, `issue_id`/`component_id`, `translation`, `forms`, `author`, `reason`).
14. `bmt_review_items` — export pending review items (with inline `items`, `limit`, `offset`, `next_offset`), import inline/file review decisions (`proposed_translation`), or run scoped `audit_policy` to scan accepted `out/*.json` rows and optionally enqueue violations into `reports/review.jsonl` (`action`: `export|import|audit_policy`, `file_path`, `items`, `rule`, `enqueue`, `limit`, `only`).
15. `bmt_verify_output` — verify `out/*.json` chunks and optional final output XML for the active project (`xml_path`, `output_path`).
16. `bmt_task_next` — issues next translation task (`pack_scenes`, `inline`, `worker`, temporary `only`). If accepted output violates current validation rules, it idempotently enqueues scoped repairs and returns `state="review_required"` with `next_action.action="review_items"` instead of issuing a translation task.
17. `bmt_task_submit` — submits inline `response` dict **or** `response_path`, supports `worker`, `op_id` (idempotent replay), and `next=true` (combined submit + next).
18. `bmt_operation_status` — recovers persisted outcome of `op_id` after disconnect.
19. `bmt_finalize` — pre-flight validated XML assembly (`xml_path`, `output_path`, `dry_run`, `allow_partial`).
20. `bmt_resume` — runs discovery and opens only an exact `resume_project` match. Returns `discovery`, `project`, `doctor`, and scoped `progress`; other discovery statuses return `opened=false` without changing the active project. Inputs: `game`, `source_path`, `source_kind`, optional `work_root`, `only`, `read_only` (defaults to `false`). It never creates or updates work.
21. `bmt_server_restart` — replies, then re-executes the current MCP process while keeping stdio open. Its in-memory project session resets and must be reopened; project files are not changed.

## Lookup and task compatibility

- Open a project first. `bmt_glossary_lookup` defaults to `source="glossary"` and `mode="full"`. For routine translation request `source="all"` and `mode="auto"` explicitly. Use `source="bdd"` for official localization only. Pass either `query` or up to 20 `queries`. Optional `grup` and `champ` apply to the entire batch and rank matching BDD contexts first.
- `exact` restricts BDD results to exact matches. `auto` also considers normalized matches and falls back to broader search when neither exists. `examples` and `full` allow broader results. Inspect the returned status before treating an empty result as a missing term.
- `only` can temporarily narrow `bmt_project_open`, `bmt_task_next`, `bmt_progress`, and policy audits without changing `manifest.json` or `project_id`. `bmt_project_start` already opens the project.
- Use only parameters advertised by the connected server. `compact_ack` is a Worker option outside the current MCP input schema. If `mode` is missing from the lookup schema after an upgrade, check the configured executable and reconnect the client.

## Payload Delivery Tiers

Every task/lookup separates data into three tiers so nothing critical is ever dropped:

| Category | Tier 1 — Always Required | Tier 2 — Contextual (Budgeted) | Tier 3 — On-Demand (Local Evidence) |
|---|---|---|---|
| `entity` | `task_id`, `dispatch_id`, `project_id`, `targets`, `target_meta`, confirmed `terms`/`target_terms`, game rules | bounded EET metadata, semantic icon, duplicate group hints | full BDD usage examples, history |
| `dialogue` | `targets`, `speaker`, `edid`, confirmed `terms`, scene order, gender/register rules | nearby lines in both directions, short `SCTX` hint, quest summary | full quest chain, alternate BDD hits |
| `quest` | `targets`, stage/index metadata, quest title, confirmed `terms` | related quest summary | full stage history, review items |
| `book` | full target text in ordered parts, HTML/engine markers 1-for-1, confirmed `terms` | title/book reference match | full book comparison snippets |
| `script` | `SCPT.SCDA` targets verbatim, identifiers/commands/line structure rules (`SCTX` ignored) | short comment context | full surrounding record dump |

For all six game profiles, the task keeps EET `COMMENTAIRE` key/value metadata and short unlabeled details up to 640 characters per record. Audio and mesh paths are omitted. Known numeric EET `ICON` values are converted to short semantic labels. Dialogue context stays inside the same scene and may include up to two lines before and after the current batch, plus up to two already translated lines between target rows. `PERSO`, record IDs, and status values remain available to the engine for their own purposes and are not sent as translation context.

## Error Separation
- JSON-RPC protocol errors: `-32700` (parse), `-32600` (invalid request), `-32601` (method not found), `-32602` (unknown tool).
- Tool/domain errors: `result.isError: true` with JSON body `{"ok": false, "error": {"code": "...", "message": "..."}}`.
