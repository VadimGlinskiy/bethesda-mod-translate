# Установка bethesda-mod-translate (Portable для Windows)

Один сервер обслуживает Skyrim, Fallout 4, Fallout: New Vegas, Fallout 3, Oblivion и Morrowind. Отправьте агенту один запрос — он сам скачает portable-релиз и настроит клиент:

> Установи навык `bethesda-mod-translate` для текущего клиента из последнего portable-релиза https://github.com/VadimGlinskiy/bethesda-mod-translate/releases/latest: скачай `BethesdaModTranslate-*.zip` (и сверь `SHA256SUMS.txt`), распакуй в постоянную папку (например, `D:\Tools\BethesdaModTranslate`, если ещё не скачан), затем запусти штатный установщик `.\bethesda-translate.exe setup --agent <id> --json` и проверь `.\bethesda-translate.exe doctor --agent <id> --json`. Не клонируй репозиторий, не ставь Python, не выдумывай `--allowed-root` сам и не проси меня править конфиг вручную, пока не попробуешь `setup`. Сохрани остальные серверы, настройки и проекты. Перевод пока не начинай. Если `setup` заблокирован, покажи точную ошибку и вывод `--dry-run --json`. Если нужно переподключение, объясни, что сделать. После подключения вызови `bmt_engine_info` в чате.

Если папка с экспортами XML уже есть, можно сразу добавить в запрос «разреши доступ к папке `D:\Mods`» — или указать её позже при первом переводе.

## Ручная установка

Выберите идентификатор клиента из [таблицы](docs/install/README.md). Пример для OpenCode из распакованной папки сборки (Python не нужен):

```powershell
.\bethesda-translate.exe setup --list --json
.\bethesda-translate.exe setup --agent opencode --allowed-root "D:\Mods" --dry-run --json
.\bethesda-translate.exe setup --agent opencode --allowed-root "D:\Mods" --json
.\bethesda-translate.exe doctor --agent opencode --json
```

В установленном навыке файл `engine.json` хранит путь `engine_root` и массив `engine_command`. Запускайте исполняемый файл и аргументы отдельно. Если пути недоступны, найдите рабочую копию движка до изменения настроек.

- Поддерживаемые идентификаторы — `opencode`, `codex`, `claude-code`, `gemini-cli`, `antigravity`, `qwen-code`, `vscode`, `copilot-cli` и `kiro`.
- Если найден только один клиент, можно опустить `--agent`. Для нескольких укажите `--agents codex,opencode`. Используйте `--all` только для установки во все обнаруженные клиенты.
- Для внешнего work добавьте ещё один `--allowed-root` с его путём. Штатный work движка доступен автоматически. Не открывайте весь диск.
- Установщик выбирает каталог клиента, копирует инструкции и карточки, делает резервную копию изменяемого конфига и регистрирует MCP. Сохраните каталог движка.

## Если клиент сам управляет MCP

В актуальных исходниках `setup --skill-only` копирует комплект навыка и выводит настройки для регистрации. Конфигурация клиента остаётся без изменений. Для просмотра без установки добавьте `--dry-run`. Старые версии могут проигнорировать неизвестный флаг и выполнить обычную установку. Сначала проверьте наличие поля `mcp_configs` в пробном выводе.

[Команды для OpenCode, Codex, Claude Code и Gemini CLI и форматы остальных клиентов](docs/install/README.md#регистрация-через-клиент).

## Проверка и обновление

В `doctor --agent <id> --json` проверьте `runtime`, `clients.<id>.status`, `mcp_registered`, `skill` и `server_probe`. Общего `ok=true` недостаточно для подтверждения регистрации. Статус `server_verified` относится к тестовому процессу сервера. Поля `client_connected` и `session_verified` могут оставаться `unknown`.

Переподключите MCP в клиенте и вызовите `bmt_engine_info` в чате. Проверьте `bmt_doctor` для выбранной игры. Для всех шести баз используйте `doctor --json` или `--list-games`. Ориентируйтесь на `bdd_status`. Поле `bdd_exists` в CLI может учитывать архив.

```powershell
python bethesda_translate.py setup --repair --agent opencode --allowed-root "D:\Mods"
python bethesda_translate.py setup --upgrade --agent opencode --allowed-root "D:\Mods"
```

Выберите нужную команду. `--repair` восстанавливает подключение. Для `--upgrade` сначала получите совместимую версию движка и запустите команду из её папки. Установщик берёт комплект из текущего каталога движка или из указанного `--candidate`, сам обновления из сети не скачивает. При обновлении перечислите все нужные корни доступа. Сохраните прежнюю сборку до проверки новой.

После обновления переподключите сервер. Сверьте путь запуска и [схемы инструментов](contracts/mcp_tools.md), включая `mode` у `bmt_glossary_lookup`. Если параметра нет, полностью перезапустите клиент и проверьте схему в новой сессии.

## Документация

- [docs/install/README.md](docs/install/README.md) — таблица клиентов, ветки OpenCode 1.x/2.x, пошаговая установка.
- [docs/CLIENTS.md](docs/CLIENTS.md) — точные пути конфигов и каталогов навыков для всех девяти клиентов.
- [docs/MCP_SETUP.md](docs/MCP_SETUP.md) — ручная регистрация MCP и протокол.
- [docs/INSTALL_LAYOUT.md](docs/INSTALL_LAYOUT.md) — где лежат данные, `work/`, реестр проектов и почему обновление не теряет `project_id`.
- [SKILL.md](SKILL.md) — рабочий процесс перевода для агента.

## Диагностика

### В чате нет инструментов `bmt_*` («сервер отвечает, инструментов нет»)

1. `python bethesda_translate.py doctor --agent <agent> --json` — проверьте
   `server_probe.status` (`server_verified`) и `clients.<agent>.mcp_registered`.
2. Перезапустите клиент полностью: список инструментов MCP загружается на старте.
3. В конфиге клиента должна быть ровно одна собственная запись с командой
   `... mcp --stdio`. Если обнаружены дубликаты `bethesda-mod-translate` и
   `bethesda_mod_translate`, запустите восстановление.
   ```powershell
   python bethesda_translate.py setup --repair --agent <agent>
   ```
4. Если клиент показывает сервер с ошибкой — посмотрите его MCP-лог и запустите
   сервер вручную: `python bethesda_translate.py mcp --stdio` (он читает JSON-RPC
   со stdin; это не интерактивная команда).

### OpenCode 1.x против 2.x

- 1.x: серверы лежат прямо в `mcp.<name>` (или `mcp.servers` в новых сборках 1.19.x).
- 2.x: `mcp.servers.<name>`, конфиг может быть JSONC с комментариями.
- Если требуется менять JSONC с комментариями, установщик возвращает `jsonc_comments_present`. Используйте [регистрацию через клиент](docs/install/README.md#регистрация-через-клиент), чтобы сохранить комментарии.
- Навык OpenCode загружает из общего `~/.agents/skills` (и из нативного
  `~/.config/opencode/skills`); doctor проверяет оба корня.

### Python / PATH

- После запуска установщик ищет собранный EXE, текущий Python, затем
  `py -3`; стор-заглушка Windows Store отсеивается.
- Если runtime `missing`: установите Python 3.10+ (или используйте portable-сборку
  для Windows) и передайте путь явно: `setup --runtime "C:\Python312\python.exe"`.

### Неверный профиль игры / `UNKNOWN_GAME_PROFILE`

- Допустимые id и алиасы: `skyrim` (`sky`,`sse`), `fallout4` (`fo4`),
  `fallout3` (`fo3`), `vegas` (`fnv`), `oblivion` (`obl`), `morrowind` (`mw`).
- Игра в `--game`/`bmt_project_open` должна совпадать с `manifest.json` и таблицей
  `meta` проекта; иначе открытие вернёт `GAME_PROFILE_MISMATCH` без изменения `work/`.

### BDD отсутствует / индексируется / повреждена

- `missing`: положите архив `BDD_*.xml.gz` в `data/<game>/` (пути в `games/profiles.json`)
  и выполните индексацию: `python bethesda_translate.py --game <id> index-bdd`.
- `archive_available`: архив есть, но `bdd.sqlite` ещё не собран — запустите
  `python bethesda_translate.py --game <id> index-bdd` и повторите диагностику.
- `indexing` — дождитесь окончания индексации. `ready` — индекс прошёл проверку.
- `corrupted`: сохраните повреждённый индекс отдельно и пересоберите его из проверенного архива.

### Пути вне разрешённого корня (`forbidden_path`)

- MCP с `--allowed-root` разрешает доступ только внутри указанных корней и
  собственного `work/`. Добавьте корень: перезапустите setup с нужным
  `--allowed-root` (repair сохранит уже заданные корни в аргументах сервера).
- Пути с пробелами и кириллицей поддерживаются; если клиент передаёт путь в
  кавычках — используйте абсолютный путь.

### Конфиг повреждён или доступ запрещён

- `corrupt_json`/`corrupt_toml`: установщик не перезаписывает повреждённый файл.
  Восстановите его из резервной копии в `work/.setup_backups/` (или из бэкапа
  клиента), затем повторите setup.
- `write_failed` / доступ запрещён: закройте редактор конфига и клиент, снимите
  атрибут «только для чтения», повторите.
- Удалить интеграцию: `python bethesda_translate.py setup --remove --agent <agent>`
  (удаляются только записи установщика и его каталоги навыка; `work/`, BDD и
  глоссарии не трогаются).
