# Перевод модов Bethesda на русский

`bethesda-mod-translate` переводит с английского на русский тексты из XML, выгруженного через ESP-ESM Translator. Поддерживаются Morrowind, Oblivion, Skyrim, Fallout 3, Fallout: New Vegas и Fallout 4.

По умолчанию переводит ваш агент. Ему нужен доступ к файлам и командам на компьютере. Для запуска из исходников нужен Python 3.10+. Отдельный ключ API или сервер модели для этого режима не требуется.

## Установка

Перед тем как писать промпты на перевод, сделайте три шага один раз:

1. **Поставьте Python 3.10+**, если его ещё нет (Windows — в одну команду через встроенный `winget`, затем перезапустите терминал; при ручной установке с python.org отметьте **«Add python.exe to PATH»**):

   ```powershell
   winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
   ```

2. **Склонируйте репозиторий**:

   ```powershell
   git clone https://github.com/VadimGlinskiy/bethesda-mod-translate.git
   ```

3. **Установите навык и MCP одной командой** (подробности и troubleshooting — в [INSTALL.md](INSTALL.md)):

   ```powershell
   cd "<путь_к_репо>\bethesda-mod-translate"
   python bethesda_translate.py setup --agent opencode --allowed-root "<папка_с_XML>"
   python bethesda_translate.py doctor --agent opencode
   ```

   Идентификатор клиента: `opencode`, `codex`, `claude-code`, `gemini-cli`, `antigravity`, `qwen-code`, `vscode`, `copilot-cli`, `kiro` (или `--all`). Установщик сам находит Python/EXE, копирует комплект навыка в `~/.agents/skills/bethesda-mod-translate`, делает резервную копию конфига, прописывает MCP-сервер и проверяет stdio. После установки **перезапустите клиент** и вызовите `bmt_engine_info`.

   Ручная копия `SKILL.md` + `references/` в `~/.agents/skills/bethesda-mod-translate/` остаётся запасным вариантом; ручная регистрация MCP описана в [docs/MCP_SETUP.md](docs/MCP_SETUP.md), пути всех клиентов — в [docs/CLIENTS.md](docs/CLIENTS.md).

Официальные базы терминологии (BDD) для всех 6 игр уже лежат в репозитории (`data/<game>/BDD_*.xml.gz`) и распаковываются автоматически при первом запуске.

## Первый перевод

1. Откройте мод в ESP-ESM Translator и экспортируйте текст в XML.
2. Укажите агенту игру и путь к экспорту. В примере ниже замените Skyrim и путь на свои.
3. Когда агент закончит перевод и проверит результат, импортируйте копию `MyMod_ru.xml` в ESP-ESM Translator. Новые переводы получают статус `50`.

> Используй навык `bethesda-mod-translate`. Переведи на русский `D:\Mods\MyMod.xml` для Skyrim. Если перевод уже начат, проверь прогресс и продолжи в той же рабочей папке. Сохрани результат в отдельный XML и сообщи путь к нему.

**Сохраните рабочую папку мода.** В ней остаются очередь заданий, переводы и решения по глоссарию. Она понадобится, если вы прервёте работу или автор выпустит обновление.

## Другие задачи

<details>
<summary>Перевести часть мода</summary>

**Имена персонажей, предметы, места и фракции**

> Используй навык `bethesda-mod-translate`. Переведи на русский только сущности из `D:\Mods\MyMod.xml` для Skyrim (`--only entity`). Если проект уже есть, продолжи в нём.

**Стадии квестов и записи в журнале**

> Используй навык `bethesda-mod-translate`. Переведи на русский только тексты заданий из `D:\Mods\MyMod.xml` для Skyrim (`--only quest`). Если проект уже есть, продолжи в нём.

**Темы диалогов и реплики**

> Используй навык `bethesda-mod-translate`. Переведи на русский только диалоги из `D:\Mods\MyMod.xml` для Skyrim (`--only dialogue`). Если проект уже есть, продолжи в нём.

**Книги, записки и терминалы**

> Используй навык `bethesda-mod-translate`. Переведи на русский только книги, записки и терминалы из `D:\Mods\MyMod.xml` для Skyrim (`--only book`). Если проект уже есть, продолжи в нём.

**Сообщения в скриптах**

> Используй навык `bethesda-mod-translate`. Переведи на русский только сообщения в скриптах из `D:\Mods\MyMod.xml` для Oblivion (`--only script`). Сохрани исполняемый код без изменений. Если проект уже есть, продолжи в нём.

Категории можно объединять, например `--only entity,quest`. Если нужны и названия квестов, и записи журнала, выберите обе категории. Доступность полей скриптов зависит от игры.

</details>

<details>
<summary>Оценить объём работы или собрать глоссарий</summary>

> Используй навык `bethesda-mod-translate`. Оцени объём перевода `D:\Mods\MyMod.xml` для Skyrim. Для нового мода используй `estimate`, для начатого — `progress`. Покажи объём по категориям и сколько осталось перевести. Перевод пока не начинай.

> Используй навык `bethesda-mod-translate`. Переведи сущности из `D:\Mods\MyMod.xml` для Skyrim и обнови глоссарий. Если он уже есть, сохрани утверждённые варианты. Покажи спорные названия. Диалоги пока не переводи.

</details>

<details>
<summary>Продолжить прерванный перевод или перейти на новую версию мода</summary>

**Если файл тот же**

> Используй навык `bethesda-mod-translate`. Найди проект `D:\Mods\MyMod.xml` для Skyrim, проверь `progress` и продолжи с незавершённых заданий. Не запускай `prepare` повторно.

**Если автор обновил мод**

> Используй навык `bethesda-mod-translate`. Сравни новый экспорт `D:\Mods\MyMod_v2.xml` для Skyrim с проектом `work\MyMod` через `update-preview`. Перенеси совпавшие переводы через `update`. Переведи новые и изменённые строки, а неоднозначные совпадения покажи отдельно.

</details>

<details>
<summary>Перевести DLC или патч к готовому моду</summary>

Память переводов (`main_tm.sqlite`) позволяет повторно использовать совпавшие строки. Глоссарий помогает сохранить имена и названия из основного мода.

> Используй навык `bethesda-mod-translate`. Переведи `D:\Mods\DLC.xml` для Skyrim с учётом основного мода из `work\Main`. Если перевод DLC уже начат, продолжи его. Для нового проекта подключи глоссарий основного мода и память переводов. Если базы памяти ещё нет, создай её из `work\Main\Main_ru.xml` через `tm-import`.

Вручную для нового DLC выполните из папки проекта следующие команды. Если база уже готова, пропустите первую.

```powershell
python bethesda_translate.py --game skyrim tm-import "work\Main\Main_ru.xml" --db "work\Main\main_tm.sqlite"
python bethesda_translate.py --game skyrim prepare "D:\Mods\DLC.xml" --work "work\DLC" --tm "work\Main\main_tm.sqlite" --extra-glossary "work\Main\glossary.json"
```

</details>

<details>
<summary>Проверить готовый перевод</summary>

Для вычитки есть отдельный навык [mod-translation-qa](https://github.com/VadimGlinskiy/mod-translation-qa).

> Используй навык `mod-translation-qa`. Проверь `D:\Mods\MyMod_ru.xml` для Skyrim. Покажи ошибки с оригиналом и соседними репликами, если они доступны. Файл не меняй.

</details>

## Запуск из командной строки

Команды выполняются из папки репозитория. Команда `--list-games` показывает, нашёл ли переводчик базу официальной локализации (`bdd.sqlite`). Путь можно указать в `games/profiles.json`, переменной `BDD_SOURCE` или параметре `--bdd`.

<details>
<summary>Перевод через CLI</summary>

```powershell
python bethesda_translate.py --list-games
python bethesda_translate.py --game skyrim start "D:\Mods\MyMod.xml" --work "work\MyMod"
python bethesda_translate.py --game skyrim lookup "Dragonborn" "Whiterun"
python bethesda_translate.py --game skyrim progress --work "work\MyMod"
```

Для существующего проекта начните с `progress`. Когда очередь готова, получите задание, подготовьте ответ и передайте его через `submit-task`. Параметр `--next` сразу возвращает следующее задание.

```powershell
python bethesda_translate.py --game skyrim next-task --work "work\MyMod" --pack-scenes --inline
python bethesda_translate.py --game skyrim submit-task --work "work\MyMod" --task-id "<id>" --response "<ans.json>" --next
```

Когда очередь вернёт `apply-output`, соберите перевод в отдельный файл.

```powershell
python bethesda_translate.py --game skyrim finalize "D:\Mods\MyMod.xml" --work "work\MyMod" --output "work\MyMod\MyMod_ru.xml"
```

</details>

<details>
<summary>Локальная модель в LM Studio или llama-server</summary>

Запустите локальный сервер, укажите его адрес и имя загруженной модели в `config.json` по [описанию настроек](docs/CONFIG.md). Для продолжения после остановки добавьте `--resume`.

```powershell
python bethesda_translate.py --game skyrim translate "D:\Mods\MyMod.xml" --work "work\MyMod" --mode local --config config.json --output "D:\Mods\MyMod_ru.xml"
```

</details>

<details>
<summary>Постоянный процесс и MCP</summary>

[Настройка MCP](docs/MCP_SETUP.md) **обязательна** для работы агентов через инструменты `bmt_*`. Для собственной программы доступен [протокол JSON Lines](contracts/worker.md). Для MCP укажите каталог, в котором лежат исходные XML (каталог `<repo>\work` добавляется автоматически).

```powershell
python bethesda_translate.py worker --stdio
python bethesda_translate.py mcp --stdio --allowed-root "D:\Mods"
```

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
- [docs/CLI_PROTOCOL.md](docs/CLI_PROTOCOL.md) — команды и коды возврата
- [docs/MCP_SETUP.md](docs/MCP_SETUP.md) — подключение MCP в Codex и других клиентах
- [contracts/worker.md](contracts/worker.md) — протокол `worker --stdio`
- [contracts/mcp_tools.md](contracts/mcp_tools.md) — список инструментов MCP

## Тесты

```powershell
python -m unittest discover -s tests -v
```
