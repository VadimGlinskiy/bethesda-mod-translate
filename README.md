# Перевод модов Bethesda на русский

Навык переводит моды Skyrim, Oblivion, Morrowind, Fallout 3, Fallout: New Vegas и Fallout 4 из XML ESP/ESM Translator. Проекты сохраняют прогресс, очередь и глоссарий после перерыва.

Текст переводит ваш агент через локальный MCP-сервер. Ему нужен доступ к файлам и командам на компьютере. Отдельный API-ключ для движка не нужен. Архивы официальных баз локализации (BDD) для всех шести игр входят в репозиторий. При первом использовании движок создаёт индекс SQLite.

Явная русская обсценная лексика отклоняется при приёме ответа, переносе между версиями и финальной проверке XML (грубая речь передаётся разговорными, но необсценными средствами). Исходный XML и базы BDD не изменяются. Как устроен фильтр и его ограничения — в [docs/QUALITY_BOUNDARIES.md](docs/QUALITY_BOUNDARIES.md#проверка-обсценной-лексики).

## Как это работает

```mermaid
flowchart LR
    EET["ESP-ESM Translator"] -->|"экспорт"| XML["MyMod.xml"]
    XML --> PREP["Подготовка проекта (work/, BDD, глоссарий)"]
    PREP --> MCP["Перевод и продолжение через MCP (bmt_*)"]
    MCP -->|"проверки и очередь"| FIN["Сборка отдельного MyMod_ru.xml"]
    FIN --> QA["Проверка в mod-translation-qa"]
    QA -->|"импорт (статус 50)"| EET
```

Текстовый маршрут: экспорт `MyMod.xml` из ESP-ESM Translator → подготовка проекта в `work/` с подключением BDD и глоссария → перевод очередью заданий через MCP (с сохранением прогресса и возобновлением после перерыва) → сборка в **отдельный** `MyMod_ru.xml` (исходник не перезаписывается) → независимая проверка в `mod-translation-qa` (опционально с ручной вычиткой в `ModQA.exe`) → импорт обратно в ESP-ESM Translator со статусом `50`.

## Замеры (локальный движок, без ожидания модели)

Все числа ниже получены локальными бенчмарками при `live_llm_calls: 0` (Windows 11 `10.0.26100`). Фактический расход оплачиваемых токенов и общее время перевода зависят от выбранной модели и клиента и здесь **не оцениваются**.

| Режим (`5× (engine_info/list_games + progress)` = 10 вызовов, Python 3.12.16) | PID | Холодный старт | Медиана | p95 | Всего |
|---|---:|---:|---:|---:|---:|
| CLI (`python_source`) | `10` | `106.16 ms` | `185.41 ms` | `265.34 ms` | `1 852.96 ms` |
| CLI (`portable_exe`) | `10` | `103.67 ms` | `153.38 ms` | `227.58 ms` | `1 551.79 ms` |
| `worker --stdio` (EXE) | `1` | `100.05 ms` | `0.30 ms` | `1.47 ms` | `127.83 ms` |
| `mcp --stdio` (EXE) | `1` | `104.20 ms` | `0.36 ms` | `1.49 ms` | `132.99 ms` |

Поиск по индексу Oblivion BDD (`51 369` строк, `47.9 MB`, Python 3.15.2): `5×` точных запросов по `idx_lower` — **`0.54 ms`**; `5×` подстрочных `LIKE '%…%'` — `331.93 ms`. Подробнее и скрипты воспроизведения — в [reports/token_comparison.md](reports/token_comparison.md), [reports/runtime_call_metrics.json](reports/runtime_call_metrics.json) и [reports/bdd_search_index_benchmark.json](reports/bdd_search_index_benchmark.json).

## Установка

Отправьте агенту один запрос:

> Установи навык `bethesda-mod-translate` из https://github.com/VadimGlinskiy/bethesda-mod-translate для текущего клиента через штатный установщик `bethesda_translate.py setup --agent <id> --json` (сначала клонируй репозиторий в постоянную папку, затем запусти `setup` и `doctor --agent <id> --json`). Не выдумывай `--allowed-root` сам и не проси меня править конфиг вручную, пока не попробуешь `setup`. Сохрани остальные серверы, настройки и проекты. Перевод пока не начинай. Если `setup` заблокирован, покажи точную ошибку и вывод `--dry-run --json`. Если нужно переподключение, объясни, что сделать. После подключения вызови `bmt_engine_info` в чате.

Если папка с экспортами XML уже есть, можно сразу добавить в запрос «разреши доступ к папке `D:\Mods`» — или указать её позже при первом переводе.

<details>
<summary>Что произойдёт после отправки запроса</summary>

1. **Проверка окружения.** Агент определит текущий клиент и проверит, есть ли `git` и Python 3.10+. Если Python нет, предложит поставить его через `winget` или использовать portable-сборку для Windows.
2. **Загрузка движка.** Если репозитория ещё нет на диске, агент склонирует его в постоянную папку (не во временную — в ней хранятся движок, архивы баз и папка `work/`).
3. **Копирование навыка.** Установщик `bethesda_translate.py setup` скопирует `SKILL.md` и карточки игр в каталог навыков вашего клиента и запишет пути в общий файл `~/.config/bethesda-skills/paths.json`.
4. **Настройка MCP с бэкапом.** Перед изменением конфига клиента создаётся резервная копия. В конфиг добавляется только сервер `bethesda_mod_translate`; остальные серверы, настройки и проекты остаются без изменений.
5. **Проверка запуска и баз.** Установщик проверит, что MCP-сервер отвечает по stdio. `doctor` покажет статус BDD всех шести игр.
6. **Переподключение и тест.** Если новый сервер ещё не виден в текущем чате, агент объяснит, как перезапустить или переподключить клиент. После этого он вызовет `bmt_engine_info`, чтобы подтвердить работу инструментов.

Перевод на этом этапе не запускается, и никакие ваши XML-файлы не изменяются.

</details>

<details>
<summary>Проверить установку (если сомневаетесь, всё ли подключилось)</summary>

Отправьте агенту этот запрос в новом чате:

> Проверь установку `bethesda-mod-translate` без запуска перевода. Вызови в чате MCP-инструмент `bmt_engine_info` и покажи его реальный ответ (`version`, `mode`, число инструментов и игр). Отдельно выполни `doctor --agent <id> --json` из папки движка и покажи: путь к репозиторию, путь к установленному навыку, наличие записи в конфиге клиента и статус баз (BDD) для всех шести игр. Если `bmt_engine_info` не виден в списке инструментов — прямо скажи об этом и не подменяй проверку CLI.

Как читать результат: если `bmt_engine_info` вернул ответ с **19 инструментами** и **6 играми**, а `doctor` показал установленный навык и базы — MCP подключён.

</details>

Если клиент попросит подтвердить подключение, проверьте путь к движку. После перезапуска попросите агента проверить соединение в новом чате. Ответ `bmt_engine_info` подтверждает, что инструменты доступны в этой сессии.

<details>
<summary>Клиенты и ручная установка</summary>

Выберите своего клиента и замените путь к XML. Команды выполняются из папки исходников.

| Клиент | Установка навыка и MCP |
|---|---|
| Claude Code | `python bethesda_translate.py setup --agent claude-code --allowed-root "D:\Mods"` |
| Codex | `python bethesda_translate.py setup --agent codex --allowed-root "D:\Mods"` |
| Gemini CLI | `python bethesda_translate.py setup --agent gemini-cli --allowed-root "D:\Mods"` |
| OpenCode 1.x и 2.x | `python bethesda_translate.py setup --agent opencode --allowed-root "D:\Mods"` |
| Antigravity | `python bethesda_translate.py setup --agent antigravity --allowed-root "D:\Mods"` |
| Qwen Code | `python bethesda_translate.py setup --agent qwen-code --allowed-root "D:\Mods"` |
| VS Code | `python bethesda_translate.py setup --agent vscode --allowed-root "D:\Mods"` |
| GitHub Copilot CLI | `python bethesda_translate.py setup --agent copilot-cli --allowed-root "D:\Mods"` |
| Kiro | `python bethesda_translate.py setup --agent kiro --allowed-root "D:\Mods"` |

Если клиент сам управляет MCP или в JSONC есть комментарии, используйте [отдельную установку навыка и регистрацию через клиент](docs/install/README.md#регистрация-через-клиент). Выберите один способ, чтобы не создавать второй сервер.

[Пути и способы переподключения](docs/CLIENTS.md) · [Установка и диагностика](INSTALL.md) · [Ручная регистрация MCP](docs/MCP_SETUP.md)

**Portable для Windows.** Если у вас есть готовая сборка, распакуйте её целиком. Из папки с EXE выполните команды для своего клиента. Отдельный Python не нужен.

```powershell
.\bethesda-translate.exe setup --agent opencode --allowed-root "D:\Mods"
.\bethesda-translate.exe doctor --agent opencode --json
```

**Из исходников.** Нужен Python 3.10 или новее. В Windows его можно установить через `winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements`. После установки откройте новый терминал. Если исходники уже есть, перейдите в их папку и пропустите клонирование.

```powershell
git clone https://github.com/VadimGlinskiy/bethesda-mod-translate.git
cd bethesda-mod-translate
python bethesda_translate.py setup --list
python bethesda_translate.py setup --agent opencode --allowed-root "D:\Mods"
python bethesda_translate.py doctor --agent opencode --json
```

Установщик выбирает каталог навыка для клиента, копирует инструкции и карточки игр, сохраняет резервную копию изменяемого конфига и проверяет запуск сервера. Сохраните папку движка по указанному при установке пути.

</details>

## Обновление

Отправьте агенту этот запрос, когда выйдет новая версия:

> Обнови навык `bethesda-mod-translate` для текущего клиента: сделай `git pull` в папке репозитория (или проверь новую распакованную сборку), затем запусти `setup --upgrade --agent <id> --json` с сохранением моих `--allowed-root` и `doctor --agent <id> --json`. Папку `work/` и существующие проекты не трогай. Если нужно переподключение, объясни, что сделать. После подключения вызови `bmt_engine_info`.

<details>
<summary>Что нужно знать при обновлении</summary>

- **Ваши переводы в безопасности:** папка `work/` (очередь, принятые переводы, глоссарий и решения) при обновлении не изменяется.
- **Корни доступа (`--allowed-root`):** при `--upgrade` передайте все нужные папки с XML, чтобы они сохранились в конфиге клиента.
- **Из исходников:** достаточно `git pull` и `setup --upgrade --agent <id> --json`. Если менялся только код движка (`.py`), после `git pull` и перезапуска клиента он уже подхватится; `setup --upgrade` обязателен при изменении `SKILL.md`, карточек игр, контрактов или `engine.json`.
- **Portable для Windows:** скачайте новый `BethesdaModTranslate-1.0.0.zip` из Releases, распакуйте в отдельную папку (старую лучше сохранить до проверки новой) и выполните `.\bethesda-translate.exe setup --upgrade --agent <id> --json`.
- **Перезапуск:** после обновления полностью перезапустите клиент и проверьте связь через `bmt_engine_info`.

</details>

## Общий файл путей (`paths.json`)

Чтобы `bethesda-mod-translate` и `mod-translation-qa` всегда находили друг друга (и не клонировали дубликат репозитория), оба навыка используют общий локальный файл **`~/.config/bethesda-skills/paths.json`** (Windows: `C:\Users\<Имя>\.config\bethesda-skills\paths.json`, вне Git).

<details>
<summary>Описание ключей и значений</summary>

| Ключ | Значение | Кто заполняет |
|---|---|---|
| `schema_version` | Версия формата файла (`1`) | Скрипт / агент |
| `bmt_repo` | Папка, где установлен движок/репозиторий `bethesda-mod-translate` | `setup` / `setup --repair` / `setup --upgrade` |
| `bmt_work_dir` | Папка рабочих проектов перевода (`<bmt_repo>\work`) | `setup` / `setup --repair` / `setup --upgrade` |
| `modqa_repo` | Папка, где установлен репозиторий `mod-translation-qa` (чтобы не клонировать заново) | Агент при установке/обновлении ModQA |
| `modqa_work_dir` | Папка отчётов и баз проверок ModQA (`<modqa_repo>\work`) | Агент при установке/обновлении ModQA |
| `modqa_desktop_exe` | Путь к `ModQA.exe` для визуальной вычитки (если собран) | Агент при установке/обновлении ModQA |
| `xml_roots` | Список разрешённых папок с XML-экспортами (`--allowed-root`) | `setup` (если передан `--allowed-root`) |

Файл обновляется **автоматически** при установке, `--repair` или `--upgrade` — при переносе папки достаточно снова запустить `setup --repair` из нового места. Если путь в файле устарел, агент обязан проверить его существование на диске и обновить запись, не клонируя дубликат молча.

</details>

## Первый перевод

1. Откройте мод в ESP-ESM Translator и экспортируйте текст в XML.
2. Укажите агенту игру и путь к экспорту. В примере ниже замените Skyrim и путь на свои.
3. Когда агент закончит перевод и проверит результат, импортируйте копию `MyMod_ru.xml` в ESP-ESM Translator. Новые переводы получают статус `50`.

> Используй навык `bethesda-mod-translate`. Переведи на русский `D:\Mods\MyMod.xml` для Skyrim. Если перевод уже начат, проверь прогресс и продолжи в той же рабочей папке. Сохрани результат в отдельный XML и сообщи путь к нему.

**Сохраните рабочую папку мода.** В ней остаются очередь заданий, переводы и решения по глоссарию. Она понадобится, если вы прервёте работу или автор выпустит обновление.

## Другие команды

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

Категории можно объединять, например `--only entity,quest`. Если нужны и названия квестов, и записи журнала, выберите обе категории. Доступность полей скриптов зависит от игры. В уже начатом проекте временный `only` сужает текущую сессию без изменения `manifest.json` и без создания второй папки.

</details>

<details>
<summary>Оценить объём работы или собрать глоссарий</summary>

> Используй навык `bethesda-mod-translate`. Оцени объём перевода `D:\Mods\MyMod.xml` для Skyrim. Для нового мода используй `bmt_estimate`, для начатого — `bmt_progress`. Покажи объём по категориям и сколько осталось перевести. Перевод пока не начинай.

> Используй навык `bethesda-mod-translate`. Переведи сущности из `D:\Mods\MyMod.xml` для Skyrim и обнови глоссарий. Если он уже есть, сохрани утверждённые варианты. Покажи спорные названия. Диалоги пока не переводи.

</details>

<details>
<summary>Продолжить прерванный перевод или перейти на новую версию мода</summary>

**Если файл тот же**

> Используй навык `bethesda-mod-translate`. Найди проект `D:\Mods\MyMod.xml` для Skyrim, проверь `bmt_progress` и продолжи с незавершённых заданий. Не запускай `prepare` повторно.

**Если автор обновил мод**

> Используй навык `bethesda-mod-translate`. Сравни новый экспорт `D:\Mods\MyMod_v2.xml` для Skyrim с проектом `work\MyMod` через `bmt_update_preview`. Разрешаю служебную команду CLI `update` для переноса совпавших переводов. Переведи новые и изменённые строки, а неоднозначные совпадения покажи отдельно.

</details>

<details>
<summary>Перевести DLC или патч к готовому моду</summary>

Память переводов (`main_tm.sqlite`) позволяет повторно использовать совпавшие строки. Глоссарий помогает сохранить имена и названия из основного мода.

> Используй навык `bethesda-mod-translate`. Переведи `D:\Mods\DLC.xml` для Skyrim с учётом основного мода из `work\Main`. Если перевод DLC уже начат, продолжи его. Только для нового проекта разрешаю служебные команды CLI `tm-import` и `prepare`. Если базы памяти ещё нет, создай её из `work\Main\Main_ru.xml`. Подключи память переводов и глоссарий основного мода. Сам перевод выполняй через MCP.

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

<details>
<summary>Проверить установку, восстановить MCP или обновить навык</summary>

> Используй навык `bethesda-mod-translate`. Проверь установку, подключение MCP в этом чате и состояние баз всех шести игр. Ничего не меняй.

> Восстанови подключение MCP для `bethesda-mod-translate` в текущем клиенте. Сохрани разрешённые папки, остальные серверы и рабочие проекты. Проверь результат.

> Обнови `bethesda-mod-translate` и его MCP-сервер из официального репозитория. Сохрани локальные правки, базы и переводы. После переподключения проверь версию движка и доступные параметры инструментов.

</details>

<details>
<summary>Сверить термин с официальной локализацией</summary>

> Используй навык `bethesda-mod-translate`. Открой проект Oblivion `work\MyMod` только для чтения. Найди в BDD переводы Imperial City, Spellsword и Guard. Для неоднозначных названий покажи варианты и контекст. Не меняй проект.

</details>

## Запуск из командной строки

Команды выполняются из папки репозитория. Команда `--list-games` показывает состояние BDD в `bdd_status`. `ready` означает готовый индекс, `archive_available` — наличие исходного архива. Путь можно указать в `games/profiles.json`, переменной `BDD_SOURCE` или параметре `--bdd`.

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

[Настройка MCP](docs/MCP_SETUP.md) **обязательна** для работы агентов через инструменты `bmt_*`. Для собственной программы доступен [протокол JSON Lines](contracts/worker.md). Для MCP укажите каталоги с XML, плагинами и результатами (каталог `<repo>\work` добавляется автоматически).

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

- [Карта документации](docs/README.md) помогает выбрать руководство по задаче.
- [INSTALL.md](INSTALL.md) — установка, обновление и восстановление MCP
- [docs/INSTALL_LAYOUT.md](docs/INSTALL_LAYOUT.md) — расположение движка, баз и проектов
- [SKILL.md](SKILL.md) — инструкция для агента
- [docs/REFERENCE.md](docs/REFERENCE.md) — глоссарий, откат решений, переиндексация BDD, обновление версий модов
- [docs/CONFIG.md](docs/CONFIG.md) — настройки локальной модели
- [docs/CLI_PROTOCOL.md](docs/CLI_PROTOCOL.md) — команды и коды возврата
- [docs/MCP_SETUP.md](docs/MCP_SETUP.md) — подключение MCP в Codex и других клиентах
- [contracts/worker.md](contracts/worker.md) — протокол `worker --stdio`
- [contracts/mcp_tools.md](contracts/mcp_tools.md) — список инструментов MCP
- [docs/QUALITY_BOUNDARIES.md](docs/QUALITY_BOUNDARIES.md) — граница проверок BMT и ModQA
- [docs/RELEASE_1_0.md](docs/RELEASE_1_0.md) — отчёт о готовности 1.0

## Тесты

```powershell
python -m unittest discover -s tests -v
```
