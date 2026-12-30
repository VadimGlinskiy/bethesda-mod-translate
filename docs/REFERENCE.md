# Fallout 4 Mod Translator — Reference

Detailed reference moved out of `SKILL.md` (G04.23) to keep the hot-path prompt compact.

## Glossary lifecycle & decision store
- Keep one glossary decision store per work folder at `state/glossary_decisions.json`. `glossary.json`, `GLOSSARY.md`, `glossary_conflicts.json`, and `glossary_components.json` are rebuilt as one derived revision from accepted record evidence and saved decisions. The revision marker is written last so a partial write is detected and repaired on the next publish or build.
- Preserve existing Markdown note sections and unknown legacy annotations during migration. A legacy entry is a manual decision only when its source explicitly says `manual`. Never infer manual approval because two translation strings happen to match. If the decision store was initialized and then disappears, or the master JSON is corrupt, fail closed and report the recovery path.
- Do not admit old `TRADUIT` text solely because it is non-empty. STATUS 50, 52, 80, and 98 are not locked from the source XML alone. STATUS 99 is admitted only as final human validation.
- Task payloads may include `target_terms` (keyed to target key, overriding legacy `terms`) and `components` (contextual guidance only — never assemble mechanically).
- Glossary source and lookup indexes under `state/` are disposable caches keyed by source fingerprints. Do not edit cache files manually.

## Glossary review & rollback commands
```powershell
python $TOOL glossary-review --work "<work>"
python $TOOL glossary-review --work "<work>" --issue-id "<issue_id>" --action approve --translation "<перевод>" --author "<имя>" --reason "<обоснование>"
python $TOOL glossary-component-review --work "<work>"
python $TOOL glossary-component-review --work "<work>" --component-id "<component_id>" --action approve --translation "<форма>" --forms "<форма>" "<форма в контексте>" --author "<имя>" --reason "<обоснование>"
python $TOOL glossary-history --work "<work>" [--batch-id "<batch_id>"]
python $TOOL glossary-rollback --work "<work>" --batch-id "<batch_id>" [--apply]
python $TOOL finalize "<mod.xml>" --work "<work>" --output "<work>\<mod_ru.xml>" [--clean] [--dry-run]
```

## Re-indexing BDD (only if BDD changes)
`data\BDD_Fallout4_EN-RU.xml.gz` auto-indexes into `data\bdd.sqlite` on first run. To re-index manually:
```powershell
python $TOOL index-bdd --bdd "data\BDD_Fallout4_EN-RU.xml.gz"
python $TOOL index-bdd --bdd "D:\Projects\ESP\BDD\BDD_Fallout4_EN-RU.eet" --dump-xml "data\BDD_Fallout4_EN-RU.xml.gz"
```

## Mod Version Update (vs. Resuming Same Version)
- **Same source version:** continue with `progress --work "<work>" --json` and follow `next_action`. Never re-run `prepare` over existing progress.
- **New EET export:** run `update-preview` against the previous work folder, then `update` without `--work`. The CLI selects `work\<logical_mod_key>` or `work\<logical_mod_key>_v2` and returns `target_work`. The previous work folder stays untouched.
- Conflicts and rejected validations are saved to `<target_work>\update_conflicts.json`.
```powershell
python $TOOL update-preview "<Mod_new-export.xml>" --previous-work "<previous_work>"
python $TOOL update "<Mod_new-export.xml>" --previous-work "<previous_work>"
python $TOOL progress --work "<target_work>" --json
```

## Executor selection (`EET_TRANSLATOR_MODE`)
1. Explicit `--mode` overrides `EET_TRANSLATOR_MODE`.
2. Unset/empty or `agent` → use the queue. Do NOT probe any local/cloud server.
3. `local` → use `translate --mode local` (and `--resume`). Never silently switch executors.
