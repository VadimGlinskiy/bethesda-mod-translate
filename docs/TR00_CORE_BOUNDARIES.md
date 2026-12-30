# TR-00 · Границы общего ядра и таблица возможностей 6 профилей

Дата: `2026-12-30` · Репозиторий: `D:\Projects\skills\bethesda-mod-translate` (`core_version: "2.0.0"`, `worker protocol: "1.0"`)

## 1. Границы слоёв

| Слой | Путь | Ответственность |
|---|---|---|
| **Общее ядро** | `translator/` (`37` модулей + `cache.py`, `service.py`, `worker.py`, `mcp_server.py`) | XML-парсинг, очередь, SQLite, глоссарий, защита скриптов/маркеров, `verify-output`, `finalize` |
| **Профили игр** | `games/profiles.json`, `references/<game>.md` | Кодировка, запрещённые символы, `SKIP_FIELDS`, путь `bdd.sqlite`, `qa_profile`, алиасы |
| **Транспорты** | `bethesda_translate.py` (CLI / `worker --stdio` / `mcp --stdio`) | Приём команд, единый in-process вызов ядра, UTF-8 stdio |
| **QA (отдельный проект)** | `D:\Projects\skills\mod-translation-qa` | Независимая проверка готового XML (`modqa` / `ModQA.exe`) |

## 2. Матрица возможностей 6 профилей

| Профиль | Алиасы | Кодировка | Запрещённые символы | `SKIP_FIELDS` | `bdd.sqlite` | QA `--profile` |
|---|---|---|---|---|---|---|
| `skyrim` | `sky`, `sse`, `tes5` | UTF-8 | `ё`, `Ё`, `—`, `–`, `…` | `INFO/PERK/QUST/REFR/SCPT/TERM.SCTX` | `skyrim-mod-translator\data\bdd.sqlite` | `skyrim` |
| `fallout4` | `fo4`, `f4` | UTF-8 | нет | `INFO/PERK/QUST/REFR/SCPT/TERM.SCTX` | `fallout4-mod-translator\data\bdd.sqlite` | `fallout4` |
| `fallout3` | `fo3`, `f3` | cp1251 | `«»` | `INFO/PERK/QUST/REFR/SCPT/TERM.SCTX` | `follaut3-mod-translator\data\bdd.sqlite` | `fallout3` |
| `vegas` | `fnv`, `nv` | cp1251 | нет (в cp1251) | `INFO/PERK/QUST/REFR/SCPT/TERM.SCTX` | `vegas-mod-translator\data\bdd.sqlite` | `vegas` |
| `oblivion` | `obl`, `tes4` | cp1251 | `ё`, `Ё`, `«»`, `—`, `–`, `…` | `INFO/QUST/SCPT.SCTX`, `SCPT.SCDA` | `oblivion-mod-translator\data\bdd.sqlite` | `oblivion` |
| `morrowind` | `mw`, `tes3` | cp1251 | `—`, `–`, `…` | `INFO.SCTX`, `INFO.BNAM`, `INFO.SCVR` | `morrowind-mod-translator\data\bdd.sqlite` | `morrowind` |

## 3. Источники истины и восстановление

| Артефакт | Владелец | Роль | Восстановление |
|---|---|---|---|
| `manifest.json` | `eet_tool_impl` | `project_id`, `game`, `source_xml_sha256`, `scope` | Сверка перед `start` / `finalize` (отказ `exit 6` при чужом XML) |
| `state/project.sqlite` | `state.py` / `agent_queue.py` | Очередь задач, принятые переводы, аренда, ревью | Read-only инспекция через `inspect_project()` (`?mode=ro`) |
| `state/glossary_decisions.json` | `glossary_review_batch.py` | Ручные и утверждённые решения глоссария | Инвалидирует кэш `worker` по `(mtime_ns, size)` |
| `state/worker_ops.json` | `worker.py` | Идемпотентный журнал операций (`op_id`) | `operation.status(op_id)` после разрыва |
| `out/*.json` | `agent_queue.py` | Чанки переводов для сборки XML | Строгая проверка через `verify-output` |
| `*.tmp` | временные | Незавершённые записи | Удаляются только явным `repair.stale_temp` |

## 4. Совместимость и откат

- **Чтение проекта не мутирует данные:** `inspect_project()` и `doctor` работают strictly read-only — повторный `prepare` после них не требуется.
- **Смена версии мода:** только через `update-preview` → `update` (отдельный `target_work`).
- **Откат поставки:** `packaging/update_bundle.ps1 -Rollback` с проверкой SHA-256 через .NET.
- **Резерв:** исходные 6 репозиториев в `D:\Projects\skills\` сохранены нетронутыми как источники `bdd.sqlite` и резерв отката.
