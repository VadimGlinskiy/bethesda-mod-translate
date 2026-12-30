# Architecture (Bethesda Mod Translator Core v2.0.0)

Six standalone GitHub repositories share one canonical, zero-dependency Python stdlib core (`scripts/sync_core.py`, `translator/core/manifest.json`, 24 modules):

- `fallout4-mod-translator` (canonical source)
- `fallout3-mod-translator` (`D:\Projects\follaut3-mod-translator`)
- `vegas-mod-translator`
- `oblivion-mod-translator`
- `morrowind-mod-translator`
- `skyrim-mod-translator`

## Boundaries
- **`translator/core/`** — game-independent SQLite store, versioned migrations, classifier, view renderer, state machine, reliability/doctor, CLI protocol, domain models, workspace layout resolver.
- **`translator/profile/`** — game-specific `GLOSSARY_PROFILE`, GRUP priority order, series rules, Russian category labels.
- **Verification:** `tests/test_shared_contract.py` runs two levels:
  1. Local SHA-256 integrity against `translator/core/manifest.json` (no sibling repos required).
  2. Cross-repo parity of `core_version` and all 24 shared modules across all 6 sibling repos.
