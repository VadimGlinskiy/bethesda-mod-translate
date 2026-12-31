# CLI Protocol (`protocol_version: 2`)

## Manual translation and automation

Use [MCP](MCP_SETUP.md) for agent translation. For explicit CLI use, replace `<game>` with a game ID from `python bethesda_translate.py --list-games`. Before resuming, check `python bethesda_translate.py --game <game> progress --work <dir> --json`.

1. `python bethesda_translate.py --game <game> start [mod_xml] --work <dir>` — auto-migrates/resumes existing project or runs `prepare`.
2. `python bethesda_translate.py --game <game> next-task --work <dir> --pack-scenes --inline auto` — fetches next disjoint batch.
3. `python bethesda_translate.py --game <game> submit-task --work <dir> --task-id <id> --response <file|-> --next --inline auto` — validates, saves atomically, advances workflow.
4. `python bethesda_translate.py --game <game> finalize <mod_xml> --work <dir> --output <out> [--clean] [--dry-run]` — syncs, applies, verifies output XML, optionally cleans.

## Temporary Category Filter (`--only`, BMT-13)
`progress`, `next-task`, and `submit-task` accept optional `--only book,quest` (canonical kinds: `entity`, `script`, `quest`, `book`, `dialogue`; aliases accepted). Does not modify `manifest.json` or `project_id`. Returns `complete_partial` / `requested_scope_complete` when the selected categories finish while work remains outside scope. Error codes: `invalid_scope`, `scope_not_prepared`, `scope_mismatch`, `active_task_scope_conflict`.

## Diagnostics & Glossary Commands

Prefix the commands below with `python bethesda_translate.py --game <game>`. For installation diagnostics use `python bethesda_translate.py doctor --agent <id> --json` without a game profile. `--response` takes a file path or `-` for stdin, not an inline JSON string.

- `doctor --work <dir> [--repair]` — SQLite integrity, schema, incomplete ops, backups.
- `glossary-migrate --work <dir>` — versioned migrations + backup + legacy JSON import.
- `glossary-lookup --work <dir> --term <term> [--evidence]` — indexed single-term lookup.
- `glossary-render --work <dir> [--title <title>]` — publishes compact `GLOSSARY.md` + `reports/GLOSSARY_CONFLICTS.md`.
- `glossary-auto-resolve --work <dir> [--apply]` — safe deterministic conflict resolution (`allow_majority=False` default).
- `glossary-review-next --work <dir> [--group-series]` / `glossary-review-submit --work <dir> --response <file|->`.
- `glossary-history` / `glossary-rollback` — audited batch rollback.
- `glossary-sync --work <dir> [--apply]` — SQLite-first sync.

## Machine-Readable Error Codes (`translator/cli_protocol.py`)
`SOURCE_CHANGED`, `PROJECT_AMBIGUOUS`, `SCHEMA_TOO_NEW`, `MIGRATION_FAILED`, `STALE_DISPATCH`, `LEASE_EXPIRED`, `GLOSSARY_CONFLICT`, `OUTPUT_OUTDATED`, `ENCODING_UNSUPPORTED`, `VALIDATION_FAILED`.
