# bethesda-mod-translate

Единый монорепозиторий, скилл, CLI, постоянный JSONL-воркер и zero-dependency MCP-сервер для перевода модов всех **6 игр Bethesda** на русский язык (ESP/ESM Translator XML + официальные канонические базы `bdd.sqlite`):

`skyrim` · `fallout4` · `fallout3` · `vegas` · `oblivion` · `morrowind`

QA-проверка после `finalize` вынесена в отдельный проект: [mod-translation-qa](https://github.com/VadimGlinskiy/mod-translation-qa).

## Возможности

- **Один движок и один скилл вместо шести** — 37 объединённых модулей `translator/` + 6 компактных карточек `references/<game>.md` (загружается только нужная игра).
- **Три транспорта поверх одного ядра:**
  - `bethesda_translate.py --game <id|alias> ...` — автономный stateless CLI.
  - `bethesda_translate.py worker --stdio` — постоянный однопроцессный JSON Lines UTF-8 воркер (`0.61 ms` на тёплый вызов, LRU-кэш с инвалидацией по `(mtime_ns, size)`, идемпотентный журнал `worker_ops.json` по `op_id`).
  - `bethesda_translate.py mcp --stdio [--allowed-root <dir>]` — локальный MCP JSON-RPC 2.0 сервер без внешних зависимостей (11 инструментов `bmt_*`, `0.59 ms` на тёплый вызов, защита путей `--allowed-root`).
- **Целостность и безопасность:** проверка `source_xml_sha256` до миграции в `start`, pre-flight валидация в `finalize --dry-run`, транзакционный `request_review`, атомарный `--response -`, строгий `verify-output`, безопасное обновление и откат комплекта по SHA-256 (`packaging/update_bundle.ps1`).
- **Единый переносной EXE:** `dist/bethesda-translate/bethesda-translate.exe` (PyInstaller, принудительный UTF-8 stdio).

## Быстрый старт

```powershell
# Список игр и готовность баз
python bethesda_translate.py --list-games

# Старт / продолжение перевода
python bethesda_translate.py --game skyrim start "<mod.xml>" --work "<work>"
python bethesda_translate.py --game skyrim next-task --work "<work>" --pack-scenes --inline
python bethesda_translate.py --game skyrim submit-task --work "<work>" --task-id "<id>" --response "<ans.json>" --next
python bethesda_translate.py --game skyrim finalize "<mod.xml>" --work "<work>" --output "<out.xml>"

# Постоянный воркер и MCP-сервер
python bethesda_translate.py worker --stdio
python bethesda_translate.py mcp --stdio --allowed-root "D:\Projects\ESP"
```

*(Базы `bdd.sqlite` указываются в `games/profiles.json`, через переменную `BDD_SOURCE` или флаг `--bdd`.)*

## Игровые профили

| `--game` (алиасы) | Игра | Кодировка | Запрещённые символы | Карточка |
|---|---|---|---|---|
| `skyrim` (`sky`, `sse`) | Skyrim RU | UTF-8 | `ё`, `Ё`, `—`, `–`, `…` | [references/skyrim.md](references/skyrim.md) |
| `fallout4` (`fo4`) | Fallout 4 RU | UTF-8 | нет | [references/fallout4.md](references/fallout4.md) |
| `fallout3` (`fo3`) | 1C Fallout 3 | cp1251 | `«»` | [references/fallout3.md](references/fallout3.md) |
| `vegas` (`fnv`) | 1C Fallout: New Vegas | cp1251 | нет (в рамках cp1251) | [references/vegas.md](references/vegas.md) |
| `oblivion` (`obl`) | 1C Oblivion | cp1251 | `ё`, `Ё`, `«»`, `—`, `–`, `…` | [references/oblivion.md](references/oblivion.md) |
| `morrowind` (`mw`) | 1C/Akella Morrowind | cp1251 | `—`, `–`, `…` | [references/morrowind.md](references/morrowind.md) |

## Производительность (`WM-12`, собранный EXE)

| Транспорт | PID | Вызовов | Холодный старт | Средн. на тёплый | Всего |
|---|---:|---:|---:|---:|---:|
| CLI (`WM-01`, `portable_exe`) | `8` | `8` | `145.7 ms` | `~211–2 302 ms` | `6 944.6 ms` |
| `worker --stdio` (EXE) | `1` | `16` | `106.0 ms` | **`0.61 ms`** | **`134.9 ms`** |
| `mcp --stdio` (EXE) | `1` | `16` | `104.0 ms` | **`0.59 ms`** | **`132.0 ms`** |

Подробно: [docs/WM01_BASELINE.md](docs/WM01_BASELINE.md), [docs/WM12_REPORT.md](docs/WM12_REPORT.md).

## Документация

- [SKILL.md](SKILL.md) — единый навык для агентов
- [contracts/worker.md](contracts/worker.md) — протокол JSON Lines UTF-8 (`worker --stdio`)
- [contracts/mcp_tools.md](contracts/mcp_tools.md) — схемы 11 инструментов `bmt_*`
- [docs/MCP_SETUP.md](docs/MCP_SETUP.md) — подключение в Codex и других MCP-клиентах

## Тесты

```powershell
python -m unittest discover -s tests -v
```

Текущий статус: **`35/35 OK`**.
