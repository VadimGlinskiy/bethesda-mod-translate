# CLI Protocol (`protocol_version: 2`)

## Primary 4-Command Agent Loop
1. `python eet_tool.py start [mod_xml] --work <dir>` — auto-migrates/resumes existing project or runs `prepare`.
2. `python eet_tool.py next-task --work <dir> --pack-scenes --inline auto` — fetches next disjoint batch.
3. `python eet_tool.py submit-task --work <dir> --task-id <id> --response <file|-> --next --inline auto` — validates, saves atomically, advances workflow.
4. `python eet_tool.py finalize <mod_xml> --work <dir> --output <out> [--clean] [--dry-run]` — syncs, applies, verifies output XML, optionally cleans.

## Diagnostics & Glossary Commands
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
