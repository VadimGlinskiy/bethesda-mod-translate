# bethesda-mod-translate

Инструмент и скилл для перевода модов Bethesda на русский язык (ESP/ESM Translator XML + словари `bdd.sqlite`).

Поддерживаемые игры: Skyrim, Fallout 4, Fallout 3, Fallout: New Vegas, Oblivion, Morrowind.

## Как использовать

```powershell
# Список игр и статус баз bdd.sqlite
python bethesda_translate.py --list-games

# Перевод мода (CLI)
python bethesda_translate.py --game skyrim start "<mod.xml>" --work "<work>"
python bethesda_translate.py --game skyrim next-task --work "<work>" --pack-scenes --inline
python bethesda_translate.py --game skyrim submit-task --work "<work>" --task-id "<id>" --response "<ans.json>" --next
python bethesda_translate.py --game skyrim finalize "<mod.xml>" --work "<work>" --output "<out.xml>"

# Постоянный воркер (JSON Lines UTF-8)
python bethesda_translate.py worker --stdio

# MCP-сервер (stdio, без внешних зависимостей)
python bethesda_translate.py mcp --stdio --allowed-root "D:\Projects\ESP"
```

Путь к `bdd.sqlite` берётся из `games/profiles.json`, переменной окружения `BDD_SOURCE` или флага `--bdd`.

## Профили игр

| `--game` (алиасы) | Игра | Кодировка | Ограничения | Правила |
|---|---|---|---|---|
| `skyrim` (`sky`, `sse`) | Skyrim | UTF-8 | без `ё`, `Ё`, `—`, `–`, `…` | [references/skyrim.md](references/skyrim.md) |
| `fallout4` (`fo4`) | Fallout 4 | UTF-8 | — | [references/fallout4.md](references/fallout4.md) |
| `fallout3` (`fo3`) | Fallout 3 | cp1251 | без `«»` | [references/fallout3.md](references/fallout3.md) |
| `vegas` (`fnv`) | Fallout: New Vegas | cp1251 | в рамках cp1251 | [references/vegas.md](references/vegas.md) |
| `oblivion` (`obl`) | Oblivion | cp1251 | без `ё`, `Ё`, `«»`, `—`, `–`, `…` | [references/oblivion.md](references/oblivion.md) |
| `morrowind` (`mw`) | Morrowind | cp1251 | без `—`, `–`, `…` | [references/morrowind.md](references/morrowind.md) |

## Документация

- [SKILL.md](SKILL.md) — инструкция для агентов
- [docs/MCP_SETUP.md](docs/MCP_SETUP.md) — подключение MCP в Codex и других клиентах
- [contracts/worker.md](contracts/worker.md) — протокол `worker --stdio`
- [contracts/mcp_tools.md](contracts/mcp_tools.md) — список инструментов MCP

Проверка готового перевода: [mod-translation-qa](https://github.com/VadimGlinskiy/mod-translation-qa).

## Тесты

```powershell
python -m unittest discover -s tests -v
```
