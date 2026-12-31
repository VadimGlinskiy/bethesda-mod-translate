# Клиенты и пути установки MCP

Для девяти клиентов реализованы адаптеры установки. Автотесты проверяют регистрацию и файлы в изолированных профилях. Для подтверждения работы конкретной версии нужен вызов `bmt_engine_info` в чате после переподключения. Само наличие строки в таблице не подтверждает живой прогон.

Используйте [установщик](../INSTALL.md). Локальный сервер запускается командой `python <путь>\bethesda_translate.py mcp --stdio --allowed-root "<папка_XML>"` или через `bethesda-translate.exe` с теми же аргументами после имени скрипта. В JSON имя сервера `bethesda-mod-translate`, в TOML Codex — `bethesda_mod_translate`.

## Таблица

| Клиент (`--agent`) | Глобальный MCP-конфиг (Windows) | Формат / верхний ключ | Каталог навыков (глобально) | Доверие / перезагрузка |
|---|---|---|---|---|
| `opencode` | `%USERPROFILE%\.config\opencode\opencode.json` (или `.jsonc`); проектный `opencode.json` | JSONC; v1 `mcp.<name>` или v2 `mcp.servers.<name>`, запись `{type:"local", command:[...]}` | `~/.agents/skills/<name>` (совместимость); нативный `~/.config/opencode/skills` | Перезапуск клиента; затем `bmt_engine_info` |
| `codex` | `%USERPROFILE%\.codex\config.toml` | TOML `[mcp_servers.bethesda_mod_translate]` | `~/.agents/skills/<name>` | Перезапуск Codex |
| `claude-code` | `%USERPROFILE%\.claude.json` | JSON `mcpServers` → `{command,args}` | `~/.claude/skills/<name>` (+ `~/.agents/skills`) | `/mcp`, перезапуск |
| `gemini-cli` | `%USERPROFILE%\.gemini\settings.json` | JSON `mcpServers` | `~/.gemini/skills/<name>` | `/mcp refresh` |
| `antigravity` | `%USERPROFILE%\.gemini\config\mcp_config.json` | JSON `mcpServers` → `{command,args,env,cwd}` (без `type`) | `~/.gemini/config/skills/<name>`; также `~/.agents/skills` и legacy `~/.gemini/antigravity/skills` | `/mcp` Restart; проектный `.agents/mcp_config.json` заблокирован в Restricted Mode до доверия папки |
| `qwen-code` (`qwen`) | `%USERPROFILE%\.qwen\settings.json` | JSON `mcpServers` → `{command,args,env,cwd,timeout}` | `~/.qwen/skills/<name>`; также `~/.agents/skills` | settings hot-reload; `.mcp.json` — перезапуск; в недоверенной папке MCP отключён, нужен `qwen mcp approve` |
| `vscode` (`code`) | `%APPDATA%\Code\User\mcp.json` | **`servers`** → `{type:"stdio",command,args,env}` | `~/.copilot/skills` / `~/.agents/skills` (локальный harness читает `.agents`/`.claude`) | Workspace Trust; `MCP: List Servers` → Restart; `MCP: Reset Trust` |
| `copilot-cli` (`copilot`) | `%USERPROFILE%\.copilot\mcp-config.json` (или `$COPILOT_HOME`) | JSON `mcpServers` → `{type:"local",command,args,env,tools:["*"]}` | `~/.copilot/skills/<name>`; также `~/.agents/skills` | Доверие папки для `.mcp.json`; `/mcp` или перезапуск сессии |
| `kiro` | `%USERPROFILE%\.kiro\settings\mcp.json` | JSON `mcpServers` → `{command,args,env}` (без `type`) | `~/.kiro/skills/<name>`; CLI 3.7.1+ также `~/.agents/skills` | Включить MCP в настройках; сохранение файла переподключает сервер |

Проектные конфиги (`.mcp.json`, `.vscode/mcp.json`, `.kiro/settings/mcp.json`,
`.agents/mcp_config.json`, `.qwen/settings.json`) установщик по умолчанию не
создаёт — только глобальный профиль, чтобы не менять репозитории пользователя.

## Подтверждённые нюансы (2026-12-31)

- **Ни один из пяти новых клиентов не использует TOML или массив `command`.**
  TOML и `command: [...]` — это только Codex и OpenCode.
- **VS Code:** на конец 2026 существуют две схемы. Классический пользовательский
  `mcp.json` использует верхний ключ `servers` и `type:"stdio"`; новый общий с
  Copilot harness файл `~/.copilot/mcp-config.json` использует `mcpServers`.
  Адаптер `vscode` пишет классический `servers`; адаптер `copilot-cli` —
  `~/.copilot/mcp-config.json`.
- **Antigravity:** официальный путь — `~/.gemini/config/mcp_config.json`.
  Существующий на машине `~/.gemini/antigravity/mcp_config.json` — legacy-путь
  (туда писал сторонний установщик); текущая документация его как MCP-конфиг не
  подтверждает.
- **Qwen:** проектные имена файлов различаются между ветками документации
  (` .qwen/settings.json` в `main` против `.qwen/settings.local.json` + `.mcp.json`
  в 1.x); пользовательский путь и схема `mcpServers` стабильны.
- **Kiro:** путь `~/.kiro/settings/mcp.json` подтверждён документацией, но на
  этой машине файл ещё не создавался (есть только `~/.kiro/skills`).

## Ограничения автоматизации

- Автотесты (`tests/test_set18_clients.py`) проверяют пути, схему, установку
  комплекта и удаление в изолированном `HOME`/`APPDATA`.
- Реальный вызов инструментов в каждом клиенте после перезапуска автоматически
  не проверяется (SET-14): для каждого клиента нужен живой сеанс и доверие.
- Установка нативных плагинов/marketplace (SET-21) и матрица версий клиентов
  (SET-23) в этот адаптер не входят.
