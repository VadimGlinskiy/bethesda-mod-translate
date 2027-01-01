# MCP Tool Contracts (`contracts/mcp_tools.md`)

One shared MCP toolset serves all six Bethesda games. Project and plugin tools receive the game profile explicitly.

## Current Tools (27)

1. `bmt_engine_info` — handshake info, supported games, `default_work_dir`, `existing_work_projects`, capabilities.
2. `bmt_project_inspect` — read-only discovery (`work_dir`, optional `xml_path`, `game`).
3. `bmt_work_discover` — read-only work selection by game, source kind, logical source name, exact source SHA-256, recorded update ancestry, and numeric revision suffix (`game`, `source_path`, `source_kind`, optional `work_root`). Exact source matches resume their matching project even when a higher revision exists. Ambiguous results include candidates and do not select one.
4. `bmt_project_open` — opens one active project on the session (`work_dir`, `xml_path`, `game`, `read_only`, optional temporary `only` filter array).
5. `bmt_project_start` — prepares/starts a project (supports optional `only` filter) and opens it (`game`, `work_dir`, `xml_path`, `only`, `read_only`).
6. `bmt_project_close` — closes active project and invalidates previous `generation`.
7. `bmt_progress` — read-only progress snapshot including per-category statuses (`complete`, `in_progress`, `pending`, `blocked_review`) and optional temporary `only` summary.
8. `bmt_doctor` — read-only engine diagnostics (`source_of_truth`, BDD status, stale `*.tmp` files).
9. `bmt_estimate` — read-only volume estimate for a mod XML without starting a project (`game`, `xml_path`).
10. `bmt_update_preview` — read-only diff preview of a new mod XML against a previous work directory (`game`, `xml_path`, `previous_work`).
11. `bmt_update` — create or resume a new XML work revision, carrying validated unchanged translations and glossary decisions from the previous work directory. Returns the new `target_work` and update report (`game`, `xml_path`, `previous_work`, optional `new_work_dir`, optional `only`).
12. `bmt_glossary_lookup` — bounded pointwise or batched (<= 20) lookup in glossary and/or official game BDD (`query`/`queries`, `source`: `glossary|bdd|all`, `mode`: `auto|exact|examples|full`, `limit<=50`).
13. `bmt_glossary_review` — inspect or approve/resolve glossary term or component decisions (`kind`, `action`, `issue_id`/`component_id`, `translation`, `forms`, `author`, `reason`).
14. `bmt_review_items` — export pending review items (with inline `items`) or import inline/file review decisions (`action`: `export|import`, `file_path`, `items`).
15. `bmt_verify_output` — verify `out/*.json` chunks and optional final output XML for the active project (`xml_path`, `output_path`).
16. `bmt_task_next` — issues next translation task (`pack_scenes`, `inline`, `worker`).
17. `bmt_task_submit` — submits inline `response` dict **or** `response_path`, supports `worker`, `op_id` (idempotent replay), and `next=true` (combined submit + next).
18. `bmt_operation_status` — recovers persisted outcome of `op_id` after disconnect.
19. `bmt_finalize` — pre-flight validated XML assembly (`xml_path`, `output_path`, `dry_run`, `allow_partial`).
20. `bmt_plugin_inspect` — read-only parse and structural inspection of a binary plugin (`game`, `plugin_path`).
21. `bmt_plugin_start` — extract and create/resume a normal BMT translation project from a plugin (`game`, `plugin_path`, `work_dir`, explicit `encoding`, optional `only`, `localized_tables`).
22. `bmt_plugin_migrate_xml` — attach an existing XML work project to a binary source using unique source-text matches, then unique record/field matches for changed-source reporting. Preserves its current BMT state and never transfers a translation across a changed source string (`game`, `plugin_path`, `work_dir`, explicit `encoding`, optional `localized_tables`).
23. `bmt_plugin_finalize` — write accepted translations into a separate plugin output and verify exact expected bytes (`output_path`, optional `localized_outputs`). Its response includes the final `projection_package_path` for an exact ModQA diff.
24. `bmt_plugin_verify` — validate a plugin and optionally compare it with a baseline plus projection package.
25. `bmt_plugin_diff` — compare an output with the authorized patched result from its projection package.
26. `bmt_plugin_update_preview` — read-only compare a new plugin source with an existing work project.
27. `bmt_plugin_update` — create or resume a separate work revision under the stable logical mod name, carrying only translations accepted by the core remap rules. Ambiguous matches are left in the new project's review queue. Parameters are `work_dir`, `plugin_path`, optional `new_work_dir`, and optional `localized_tables`.

Plugin tools require a built `bethesda-plugin-core` worker. BMT searches the sibling core checkout for a release/debug binary, then uses `BETHESDA_PLUGIN_CORE_EXE` when configured. The `encoding` field is mandatory because the byte encoding belongs to the actual plugin data and must not be inferred solely from its game. MCP path authorization covers plugin, baseline, package, output and nested localized-table paths.

## Lookup and task compatibility

- Open a project first. `bmt_glossary_lookup` defaults to `source="glossary"` and `mode="full"`. For routine translation request `source="all"` and `mode="auto"` explicitly. Use `source="bdd"` for official localization only. Pass either `query` or up to 20 `queries`. Optional `grup` and `champ` apply to the entire batch and rank matching BDD contexts first.
- `exact` restricts BDD results to exact matches. `auto` also considers normalized matches and falls back to broader search when neither exists. `examples` and `full` allow broader results. Inspect the returned status before treating an empty result as a missing term.
- `only` is a project-start option. `bmt_task_next` cannot narrow a wider queue by category. `bmt_project_start` already opens the project. Check progress before continuing existing work.
- Use only parameters advertised by the connected server. `compact_ack` is a Worker option outside the current MCP input schema. If `mode` is missing from the lookup schema after an upgrade, check the configured executable and reconnect the client.
- Plugin start stores the source plugin fingerprint, projection package and EET projection in `state/plugin`. Resuming the same project does not extract again. Queue dispatch and submission fail if any bound source or localized table changes.
- Plugin finalization never overwrites the source. It writes a new output file and an internal manifest under `state/plugin/output-manifests`.
- `bmt_plugin_update` creates or resumes a new revision under the stable logical mod name, using `_v2`, `_v3` as needed. The old work folder and its translation history remain untouched. Review decisions are written to the new project's `reports/review.jsonl` and remain pending until imported and validated.
- `bmt_plugin_migrate_xml` does not run fuzzy matching. It requires the original XML source in the manifest and stores a hash-bound, one-to-one row map. Only exact source-text matches can carry translations. A changed-source or unmatched row is left untranslated for review or new translation.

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
