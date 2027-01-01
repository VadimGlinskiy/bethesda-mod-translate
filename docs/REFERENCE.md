# Bethesda Mod Translator — Reference

Run these maintenance commands from the repository root. Set `$TOOL = ".\bethesda_translate.py"` in PowerShell and replace `<game>` with the full game ID. Use [MCP](MCP_SETUP.md) for agent translation.

## Glossary lifecycle & decision store
- Keep one glossary decision store per work folder at `state/glossary_decisions.json`. `glossary.json`, `GLOSSARY.md`, `glossary_conflicts.json`, and `glossary_components.json` are rebuilt as one derived revision from accepted record evidence and saved decisions. The revision marker is written last so a partial write is detected and repaired on the next publish or build.
- Preserve existing Markdown note sections and unknown legacy annotations during migration. A legacy entry is a manual decision only when its source explicitly says `manual`. Never infer manual approval because two translation strings happen to match. If the decision store was initialized and then disappears, or the master JSON is corrupt, fail closed and report the recovery path.
- Do not admit old `TRADUIT` text solely because it is non-empty. STATUS 50, 52, 80, and 98 are not locked from the source XML alone. STATUS 99 is admitted only as final human validation.
- Task payloads may include `target_terms` (keyed to target key, overriding legacy `terms`) and `components` (contextual guidance only — never assemble mechanically).
- Glossary source and lookup indexes under `state/` are disposable caches keyed by source fingerprints. Do not edit cache files manually.

## Glossary review & rollback commands
```powershell
python $TOOL --game <game> glossary-review --work "<work>"
python $TOOL --game <game> glossary-review --work "<work>" --issue-id "<issue_id>" --action approve --translation "<перевод>" --author "<имя>" --reason "<обоснование>"
python $TOOL --game <game> glossary-component-review --work "<work>"
python $TOOL --game <game> glossary-component-review --work "<work>" --component-id "<component_id>" --action approve --translation "<форма>" --forms "<форма>" "<форма в контексте>" --author "<имя>" --reason "<обоснование>"
python $TOOL --game <game> glossary-history --work "<work>" [--batch-id "<batch_id>"]
python $TOOL --game <game> glossary-rollback --work "<work>" --batch-id "<batch_id>" [--apply]
python $TOOL --game <game> finalize "<mod.xml>" --work "<work>" --output "<work>\<mod_ru.xml>" [--clean] [--dry-run]
```

## Re-indexing BDD (only if BDD changes)
`data\<game>\BDD_*.xml.gz` auto-indexes into `data\<game>\bdd.sqlite` on first run. To re-index manually:
```powershell
python $TOOL --game <game> index-bdd --bdd "data\<game>\<BDD_archive.xml.gz>"
python $TOOL --game <game> index-bdd --bdd "<path\to\BDD.eet>" --dump-xml "data\<game>\<BDD_archive.xml.gz>"
```

## Mod Version Update (vs. Resuming Same Version)
- **Same source version:** continue with `progress --work "<work>" --json` and follow `next_action`. Never re-run `prepare` over existing progress.
- **Choose the work revision:** call MCP `bmt_work_discover` with the game, source path, and source kind. An exact source hash resumes its matching project, even if a higher revision exists. For a new source hash, recorded update ancestry and numeric `_vN` suffixes identify the prior revision. An ambiguous result lists candidates without choosing one. Pass an explicit `work_root` when the work directory is outside the configured default.
- **New EET export:** when discovery returns `previous_project`, inspect with `bmt_update_preview`, then apply with `bmt_update`. The tool creates or resumes `work\<logical_mod_key>` or a numbered revision such as `work\<logical_mod_key>_v2` and returns `target_work`. The previous work folder stays untouched. The agent should continue in the returned folder.
- **Resume an existing version:** `resume_project` means the source hash already belongs to that work folder. Open it and continue its queue. `resume_update` means an update was interrupted. The result includes its prior folder and target folder so the same update can resume.
- Conflicts and rejected validations are saved to `<target_work>\update_conflicts.json`.
```powershell
python $TOOL --game <game> update-preview "<Mod_new-export.xml>" --previous-work "<previous_work>"
python $TOOL --game <game> update "<Mod_new-export.xml>" --previous-work "<previous_work>"
python $TOOL --game <game> progress --work "<target_work>" --json
```

## Executor selection (`EET_TRANSLATOR_MODE`)
1. Explicit `--mode` overrides `EET_TRANSLATOR_MODE`.
2. Unset/empty or `agent` → use the queue. Do NOT probe any local/cloud server.
3. `local` → use `translate --mode local` (and `--resume`). Never silently switch executors.
