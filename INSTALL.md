# Установка bethesda-mod-translate

Один движок и один MCP-сервер для шести игр: Skyrim, Fallout 4, Fallout 3,
Fallout New Vegas, Oblivion, Morrowind.

## Один копируемый блок (PowerShell)

```powershell
cd "<путь_к_репозиторию>\bethesda-mod-translate"
python bethesda_translate.py setup --agent <agent> --allowed-root "<папка_с_модами_XML>"
python bethesda_translate.py doctor --agent <agent>
```

- `<agent>`: `opencode`, `codex`, `claude-code`, `gemini-cli`, `antigravity`,
  `qwen-code`, `vscode`, `copilot-cli`, `kiro`. Если клиент один — `--agent`
  можно не указывать, установщик определит его сам; для нескольких клиентов
  используйте `--agent <id>` или `--all`.
- `<папка_с_модами_XML>` — корень, ниже которого лежат XML из ESP/ESM Translator
  (например `D:\Projects\ESP`). MCP сможет читать только пути внутри этого корня
  и собственного `work/`.
- Установщик: находит runtime (EXE или Python 3.10+ без правки PATH), копирует
  самодостаточный комплект навыка, делает резервную копию конфига, добавляет
  MCP-сервер `bethesda-mod-translate` и проверяет `mcp --stdio`.

После установки **перезапустите клиент** (или перезагрузите окно), затем в чате
вызовите `bmt_engine_info`. Если инструментов `bmt_*` нет — см. диагностику ниже.

Тот же сценарий одним запросом агенту:

> Установи навык bethesda-mod-translate: запусти `python bethesda_translate.py setup --agent opencode --allowed-root "<папка_с_XML>"`, затем `doctor`, и скажи, что нужно перезапустить. После перезапуска проверь `bmt_engine_info` и статус BDD выбранной игры.

## Что проверяет doctor

```powershell
python bethesda_translate.py doctor --json
python bethesda_translate.py --list-games
```

Отдельно показаны статусы: runtime, регистрация MCP, комплект навыка, ответ
сервера по stdio и шесть баз BDD (`ready` / `archive_available` / `indexing` /
`missing` / `corrupted`).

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
   `... mcp --stdio`. Дубликаты имён `bethesda-mod-translate` и
   `bethesda_mod_translate` чинит:
   ```powershell
   python bethesda_translate.py setup --repair --agent <agent>
   ```
4. Если клиент показывает сервер с ошибкой — посмотрите его MCP-лог и запустите
   сервер вручную: `python bethesda_translate.py mcp --stdio` (он читает JSON-RPC
   со stdin; это не интерактивная команда).

### OpenCode 1.x против 2.x

- 1.x: серверы лежат прямо в `mcp.<name>` (или `mcp.servers` в новых сборках 1.19.x).
- 2.x: `mcp.servers.<name>`, конфиг может быть JSONC с комментариями.
- Установщик определяет схему автоматически и **не перезаписывает JSONC с
  комментариями** — в этом случае он возвращает `jsonc_comments_present`;
  зарегистрируйте сервер вручную по [docs/MCP_SETUP.md](docs/MCP_SETUP.md).
- Навык OpenCode загружает из общего `~/.agents/skills` (и из нативного
  `~/.config/opencode/skills`); doctor проверяет оба корня.

### Python / PATH

- Установщик не зависит от PATH: ищет собранный EXE, текущий Python, затем
  `py -3`; стор-заглушка Windows Store отсеивается.
- Если runtime `missing`: установите Python 3.10+ (или используйте portable-сборку
  из SET-17) и передайте путь явно: `setup --runtime "C:\Python312\python.exe"`.

### Неверный профиль игры / `UNKNOWN_GAME_PROFILE`

- Допустимые id и алиасы: `skyrim` (`sky`,`sse`), `fallout4` (`fo4`),
  `fallout3` (`fo3`), `vegas` (`fnv`), `oblivion` (`obl`), `morrowind` (`mw`).
- Игра в `--game`/`bmt_project_open` должна совпадать с `manifest.json` и таблицей
  `meta` проекта; иначе doctor/open вернёт `GAME_PROFILE_MISMATCH` без изменения `work/`.

### BDD отсутствует / индексируется / повреждена

- `missing`: положите архив `BDD_*.xml.gz` в `data/<game>/` (пути в `games/profiles.json`)
  и выполните индексацию: `python bethesda_translate.py --game <id> index-bdd`.
- `archive_available`: архив есть, но `bdd.sqlite` ещё не собран — запустите
  `index-bdd` или первый поиск (индекс создаётся локально).
- `corrupted`: удалите `data/<game>/bdd.sqlite` и пересоберите из архива.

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
- Откатить установку: `python bethesda_translate.py setup --remove --agent <agent>`
  (удаляются только записи установщика и его каталоги навыка; `work/`, BDD и
  глоссарии не трогаются).
