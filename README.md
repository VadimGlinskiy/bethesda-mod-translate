# bethesda-mod-translate

Единый навык и CLI-точка входа для перевода модов всех 6 игр Bethesda:
`skyrim` · `fallout4` · `fallout3` · `vegas` · `oblivion` · `morrowind`.

QA-проверка после `finalize` остаётся в отдельном навыке **`mod-translation-qa`** (`D:\Projects\skills\mod-translation-qa`).

## Быстрый старт

```powershell
python D:\Projects\skills\bethesda-mod-translate\bethesda_translate.py --list-games
python D:\Projects\skills\bethesda-mod-translate\bethesda_translate.py --game skyrim --info
python D:\Projects\skills\bethesda-mod-translate\bethesda_translate.py --game fo4 start "<mod.xml>" --work "<work>"
```

## Устройство

- `bethesda_translate.py` — единый CLI-роутер (`--game <id|alias> <subcommand> ...`).
- `games/profiles.json` — единый реестр профилей 6 игр (кодировки, запрещённые символы, пути к `bdd.sqlite`, `qa_profile`).
- `SKILL.md` + `references/<game>.md` — один навык + 6 компактных карточек правил (загружается только нужная игра).
- `tests/test_unified_cli.py` — дымовой тест всех 6 игр и их баз `bdd.sqlite`.

## Статус миграции

- **Этап 1 (готов):** единый навык, единый CLI-роутер, единый `profiles.json` и 6 карточек `references/<game>.md` без дублирования 500 МБ `bdd.sqlite`. Старые 6 репозиториев не удалены и используются как проверенные движки/источники BDD.
- **Этап 2 (следующий, по желанию):** свести 6 копий `eet_tool.py` и `translator/` в одно внутреннее дерево `bethesda-mod-translate/translator/` и пересобрать один `bethesda-translate.exe`.
