# Architecture (`bethesda-mod-translate`)

One unified repository and Python stdlib core (zero external dependencies) serves all 6 Bethesda games (`skyrim`, `fallout4`, `fallout3`, `vegas`, `oblivion`, `morrowind`) via `games/profiles.json` and `translator/game_profiles.py`.

## Boundaries
- **`translator/game_profiles.py`** — canonical `GameProfile`, alias resolution (`canonicalize_game_id()`), and scoped runtime application (`scoped_game_profile()`).
- **`translator/service.py`**, **`translator/worker.py`**, **`translator/mcp_server.py`** — read-only inspection, single-PID persistent JSONL worker, and local MCP stdio server (`bmt_*` tools).
- **`translator/state.py`** — transactional SQLite project state (`schema_version: 4`, including `worker_ops` idempotency journal).
- **`data/<game>/BDD_*.xml.gz`** — bundled compressed reference databases for all 6 games (auto-indexed into local gitignored `data/<game>/bdd.sqlite` on first use).
- **`references/<game>.md`** — concise per-game rule cards loaded only for the selected game.
- **Verification:** `python -m unittest discover -s tests -q`.

## Settings, Paths, and Priority Rules

Each setting class has one canonical home. Do not mix unrelated settings into one file or add a parallel config file for an existing class.

| Setting / path | Storage | Precedence (high → low) | Owner (read / write) | Diagnostics | Interfaces | Docs |
|---|---|---|---|---|---|---|
| Game profiles (`aliases`, `label`, `encoding`, `bdd_path`, `bdd_archive`, `qa_profile`, `reference`) | `games/profiles.json` (plus `translator/game_profiles.py` for runtime `skip_fields` / `forbidden_glyphs`) | explicit game arg → project `manifest.json` / SQLite `meta` (must match) | `load_profiles_json()` / `build_game_profile()` (read-only) | `--list-games`, `--info`, `doctor`, `bmt_doctor` | CLI, Worker, MCP | `README.md`, `SKILL.md`, `references/<game>.md` |
| BDD SQLite / archive path | `games/profiles.json` (`bdd_path`, `bdd_archive`) | explicit `--bdd` → `BDD_SOURCE` env → `games/profiles.json[game].bdd_path` (fallback: `bdd_archive`) | `build_game_profile()`, `translator/setup/bdd_check.py` (read-only) | `--list-games`, `--info`, `doctor`, `bmt_doctor` | CLI, Worker, MCP | `README.md`, `INSTALL.md` |
| Shared skill & tool locations (`bmt_repo`, `bmt_work_dir`, `modqa_repo`, `modqa_work_dir`, `modqa_desktop_exe`, `xml_roots`) | `~/.config/bethesda-skills/paths.json` (outside Git) | existing JSON merged with explicit setup updates; sibling unknown keys preserved | `translator/setup/paths_registry.py` (`load_shared_paths`, `update_shared_paths`, `inspect_shared_paths`); ModQA reads in `core/doctor.py` | `doctor`, `bmt_engine_info`, `modqa doctor` | setup CLI, `doctor`, MCP info | `README.md`, `INSTALL.md` |
| Runtime vs user data root (`work/`, `config/`, `backups/`, `logs/`, `known_workspaces.json`) | `translator/setup/install_layout.py` | explicit `data_root` → `BMT_DATA_DIR` env → `%LOCALAPPDATA%\BethesdaModTranslate` (frozen or `BMT_INSTALLED=1`) → repo root (source mode) | `resolve_layout()`, `WorkspaceRegistry` (atomic JSON) | `bmt_engine_info`, `work-discover` | CLI, Worker, MCP | `docs/INSTALL_LAYOUT.md` |
| Project bindings (`project_id`, `game`, `logical_mod_key`, `source_xml`, `only_kinds`, `worker_ops`) | `<work>/manifest.json` + `<work>/state/project.sqlite` (`schema_version: 4`) | project metadata is authoritative; mismatches reject the operation | `translator/state.py`, `translator/service.py` | `bmt_doctor`, `bmt_project_inspect`, `bmt_progress` | CLI, Worker, MCP | `docs/DATA_MODEL.md`, `contracts/worker.md` |
| Process/session overrides (`--allowed-root`, temporary `only`, `BMT_*` env) | CLI args / MCP params / scoped process env | call-level `only` narrows session `only` (never widens or mutates `manifest.json`) | `translator/mcp_server.py`, `translator/scope_filter.py`, `scoped_game_profile()` | `bmt_progress`, `bmt_engine_info` | CLI, Worker, MCP | `contracts/mcp_tools.md`, `contracts/worker.md`, `docs/CLI_PROTOCOL.md` |

## Interface Parity (CLI / Worker / MCP)

- All three interfaces share the same Python engine (`translator/`), profile canonicalization (`canonicalize_game_id()`), and scope/validation rules.
- Every MCP tool in `translator/mcp_server.py` (`TOOLS` / `_TOOL_TO_METHOD`, 19 tools) maps 1-to-1 to a handler in `WorkerServer` (`translator/worker.py`, 24 methods).
- Worker-only methods are intentionally scoped to persistent-process control and maintenance: `health`, `repair.stale_temp`, `session.pause`, `session.resume`, `session.cancel`.
- `REQUIRED_MCP_TOOLS` in `translator/setup/probe.py` checks the core handshake and translation lifecycle subset (12 tools); every required tool must exist in `TOOLS`.
- Higher-level setup and maintenance commands (`setup`, `doctor`, `index-bdd`, `tm-import`, `work-clean`, `blind-sample`) stay in CLI.

## Developer Checklist for New Features

Before implementing a new setting, path, or tool:

1. Pick the single canonical home from the table above (game rule → `games/profiles.json`, machine-wide path → `paths.json`, project binding → `manifest.json` / SQLite, temporary override → CLI/MCP arg or env).
2. Define and document the exact precedence order before writing code; reject unknown or conflicting game IDs instead of falling back silently.
3. Preserve unknown sibling keys and accept legacy config files missing new optional fields.
4. Keep one shared implementation across CLI, Worker, and MCP; if an interface does not expose the feature, document why.
5. Update `TOOLS`, `_TOOL_TO_METHOD`, `contracts/mcp_tools.md`, `contracts/worker.md`, and `REQUIRED_MCP_TOOLS` (when mandatory) together.
6. Cover precedence, legacy/unknown keys, all six game profiles, and CLI/Worker/MCP parity with tests.
