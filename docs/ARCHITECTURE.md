# Architecture (`bethesda-mod-translate`)

One unified repository and Python stdlib core (zero external dependencies) serves all 6 Bethesda games (`skyrim`, `fallout4`, `fallout3`, `vegas`, `oblivion`, `morrowind`) via `games/profiles.json` and `translator/game_profiles.py`.

## Boundaries
- **`translator/game_profiles.py`** — canonical `GameProfile`, alias resolution (`canonicalize_game_id()`), and scoped runtime application (`scoped_game_profile()`).
- **`translator/service.py`**, **`translator/worker.py`**, **`translator/mcp_server.py`** — read-only inspection, single-PID persistent JSONL worker, and local MCP stdio server (`bmt_*` tools).
- **`translator/state.py`** — transactional SQLite project state (`schema_version: 4`, including `worker_ops` idempotency journal).
- **`data/<game>/BDD_*.xml.gz`** — bundled compressed reference databases for all 6 games (auto-indexed into local gitignored `data/<game>/bdd.sqlite` on first use).
- **`references/<game>.md`** — concise per-game rule cards loaded only for the selected game.
- **Verification:** `python -m unittest discover -s tests -q`.
