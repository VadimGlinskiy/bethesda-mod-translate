# bethesda-mod-translate

Перевод модов для **Skyrim, Fallout 4, Fallout 3, Fallout: New Vegas, Oblivion и Morrowind** с английского на русский. Экспортируйте мод в XML через ESP-ESM Translator, передайте файл агенту и импортируйте переведённую копию обратно.

**[Инструкция для агента](SKILL.md)** · **[Справочник](docs/REFERENCE.md)** · **[Настройки модели](docs/CONFIG.md)** · **[Подключение MCP](docs/MCP_SETUP.md)** · **[Проверка перевода](https://github.com/VadimGlinskiy/mod-translation-qa)**

## Первый перевод

Понадобятся Python 3.10+ и агент, который умеет читать файлы и запускать команды. По умолчанию переводит сам агент — отдельный API-ключ и локальный сервер не нужны.

1. В ESP-ESM Translator откройте мод и экспортируйте текст в XML.
2. Отправьте агенту сообщение, подставив игру и путь к файлу:

> Используй навык `bethesda-mod-translate`, прочитай его `SKILL.md` и карточку нужной игры из `references/`. Переведи `D:\Mods\MyMod.xml` для `<Skyrim|Fallout 4|Fallout 3|New Vegas|Oblivion|Morrowind>` на русский. Если перевод этого мода уже начат, продолжай существующую work-папку через `progress` и не запускай `prepare` повторно.

При первом запуске создаётся рабочая папка `work\MyMod\` с резервной копией, очередью и итоговым `MyMod_ru.xml`. Исходный XML не изменяется. Импортируйте готовый `MyMod_ru.xml` в ESP-ESM Translator (новые переводы получают статус `50`).

<details>
<summary>DLC, патч или дополнение к уже переведённому моду</summary>

Нужно только когда есть основной мод и дополнение/патч к нему:
- `main_tm.sqlite` (память переводов) автоматически подставляет совпавшие строки как `Auto-TM` **за 0 токенов**.
- `glossary.json` сохраняет те же имена NPC, локаций и терминов.

**Промпт агенту:**

> Используй навык `bethesda-mod-translate`, прочитай `SKILL.md` и карточку игры. Переведи `D:\Mods\DLC.xml` на русский как дополнение к `work\Main`. Если у этого DLC уже есть work-папка, продолжи её через `progress`. Если `work\Main\main_tm.sqlite` ещё нет — сначала сделай `tm-import` из `work\Main\Main_ru.xml`, затем при первом `prepare` подключи `--tm "work\Main\main_tm.sqlite"` и `--extra-glossary "work\Main\glossary.json"`.

**Вручную:**

```powershell
# 1. Сохранить переведённый основной мод в память переводов
python bethesda_translate.py --game skyrim tm-import "work\Main\Main_ru.xml" --db "work\Main\main_tm.sqlite"

# 2. Подготовить DLC с памятью и глоссарием основного мода
python bethesda_translate.py --game skyrim prepare "D:\Mods\DLC.xml" --work "work\DLC" --tm "work\Main\main_tm.sqlite" --extra-glossary "work\Main\glossary.json"
```

</details>

<details>
<summary>Готовые промпты (часть мода, оценка, глоссарий, продолжение, обновление, QA)</summary>

**Только часть мода (`--only`):**

| Категория | Что переводится | Готовый промпт |
|---|---|---|
| `entity` | Предметы, места, NPC, фракции | `Используй навык bethesda-mod-translate и переведи только сущности (--only entity) из D:\Mods\MyMod.xml для <игра> на русский. Если перевод уже начат, продолжи существующую work-папку через progress.` |
| `quest` | Названия и стадии квестов | `Используй навык bethesda-mod-translate и переведи только квесты (--only quest) из D:\Mods\MyMod.xml для <игра> на русский. Если перевод уже начат, продолжи существующую work-папку через progress.` |
| `dialogue` | Темы диалогов и реплики | `Используй навык bethesda-mod-translate и переведи только диалоги (--only dialogue) из D:\Mods\MyMod.xml для <игра> на русский. Если перевод уже начат, продолжи существующую work-папку через progress.` |
| `book` | Книги, записки, терминалы | `Используй навык bethesda-mod-translate и переведи только книги (--only book) из D:\Mods\MyMod.xml для <игра> на русский. Если перевод уже начат, продолжи существующую work-папку через progress.` |
| `script` | Сообщения из скриптов | `Используй навык bethesda-mod-translate и переведи только скрипты (--only script) из D:\Mods\MyMod.xml для <игра> на русский. Если перевод уже начат, продолжи существующую work-папку через progress.` |

Категории можно сочетать через запятую: `--only entity,quest,script`.

**Только оценка объёма (без перевода):**
> Используй навык `bethesda-mod-translate`. Оцени `D:\Mods\MyMod.xml` для `<игра>` без перевода. Если work-папка уже есть, возьми сводку через `progress`; `prepare` запускай только при первом запуске. Выведи: всего записей, Auto-BDD, сколько чанков и слов осталось. Перевод пока не начинай.

**Подготовка глоссария (до диалогов):**
> Используй навык `bethesda-mod-translate`. Найди work-папку `MyMod`. Если она есть — продолжи через `progress`. Создай `glossary.json` только при его отсутствии и сохрани существующие ручные решения. Диалоги пока не переводи.

**Продолжить прерванный перевод:**
> Используй навык `bethesda-mod-translate`. Найди существующую work-папку для `MyMod.xml`, проверь `progress` и продолжи только незавершённые задания. Не запускай `prepare` повторно и не создавай новую папку.

**Обновить перевод под новую версию мода:**
> Используй навык `bethesda-mod-translate`. Возьми старую work-папку `MyMod` и запусти `update-preview` для `D:\Mods\MyMod_v2.xml`. Затем перенеси завершённые переводы через `update` и продолжи только оставшиеся задания.

**Проверить готовый `_ru.xml` через `mod-translation-qa`:**
> Используй навык `mod-translation-qa`, прочитай его `SKILL.md` и проверь переведённый `MyMod_ru.xml` с профилем `<skyrim|fallout4|fallout3|vegas|oblivion|morrowind>`. Покажи критичные ошибки с контекстом соседних реплик, файл пока не патчь.

</details>

<details>
<summary>Перевод через LM Studio или llama-server</summary>

Загрузите модель и запустите совместимый локальный сервер (`http://127.0.0.1:1234/v1`).

```powershell
python bethesda_translate.py --game skyrim translate "D:\Mods\MyMod.xml" --work "work\MyMod" --mode local --config config.example.json --output "D:\Mods\MyMod_ru.xml"
```

После обрыва повторите команду с `--resume`.

</details>

<details>
<summary>Основные команды CLI, воркер и MCP</summary>

```powershell
# Список игр и готовность баз bdd.sqlite
python bethesda_translate.py --list-games

# Старт / продолжение / проверка / сборка
python bethesda_translate.py --game skyrim start "D:\Mods\MyMod.xml" --work "work\MyMod"
python bethesda_translate.py --game skyrim lookup "Dragonborn" "Whiterun"
python bethesda_translate.py --game skyrim progress --work "work\MyMod"
python bethesda_translate.py --game skyrim next-task --work "work\MyMod" --pack-scenes --inline
python bethesda_translate.py --game skyrim submit-task --work "work\MyMod" --task-id "<id>" --response "<ans.json>" --next
python bethesda_translate.py --game skyrim finalize "D:\Mods\MyMod.xml" --work "work\MyMod" --output "work\MyMod\MyMod_ru.xml"

# Постоянный воркер (JSON Lines UTF-8) и MCP-сервер (stdio)
python bethesda_translate.py worker --stdio
python bethesda_translate.py mcp --stdio --allowed-root "D:\Projects\ESP"
```

Путь к `bdd.sqlite` задаётся в `games/profiles.json`, переменной `BDD_SOURCE` или флагом `--bdd`.

</details>

## Профили игр

| `--game` (алиасы) | Игра | Кодировка | Ограничения шрифта | Карточка |
|---|---|---|---|---|
| `skyrim` (`sky`, `sse`) | Skyrim | UTF-8 | без `ё`, `Ё`, `—`, `–`, `…` | [references/skyrim.md](references/skyrim.md) |
| `fallout4` (`fo4`) | Fallout 4 | UTF-8 | — | [references/fallout4.md](references/fallout4.md) |
| `fallout3` (`fo3`) | Fallout 3 | cp1251 | без `«»` | [references/fallout3.md](references/fallout3.md) |
| `vegas` (`fnv`) | Fallout: New Vegas | cp1251 | в рамках cp1251 | [references/vegas.md](references/vegas.md) |
| `oblivion` (`obl`) | Oblivion | cp1251 | без `ё`, `Ё`, `«»`, `—`, `–`, `…` | [references/oblivion.md](references/oblivion.md) |
| `morrowind` (`mw`) | Morrowind | cp1251 | без `—`, `–`, `…` | [references/morrowind.md](references/morrowind.md) |

## Документация

- [SKILL.md](SKILL.md) — инструкция для агента
- [docs/REFERENCE.md](docs/REFERENCE.md) — глоссарий, откат решений, переиндексация BDD, обновление версий модов
- [docs/CONFIG.md](docs/CONFIG.md) — настройки локальной модели
- [docs/CLI_PROTOCOL.md](docs/CLI_PROTOCOL.md) — коды возврата и протокол CLI
- [docs/MCP_SETUP.md](docs/MCP_SETUP.md) — подключение MCP в Codex и других клиентах
- [contracts/worker.md](contracts/worker.md) — протокол `worker --stdio`
- [contracts/mcp_tools.md](contracts/mcp_tools.md) — список инструментов MCP

## Тесты

```powershell
python -m unittest discover -s tests -v
```
