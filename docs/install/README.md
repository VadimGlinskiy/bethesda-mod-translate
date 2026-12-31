# Установка по клиентам

Сначала — общий [INSTALL.md](../../INSTALL.md) и точные пути/схемы в
[CLIENTS.md](../CLIENTS.md). Здесь — пошаговые команды и ветки версий.

## Быстрая таблица

| Клиент | `--agent` | Конфиг | Перезагрузка |
|---|---|---|---|
| OpenCode 1.x / 2.x | `opencode` | `~/.config/opencode/opencode.json` (v1 `mcp.<n>` / v2 `mcp.servers.<n>`) | перезапуск |
| Codex | `codex` | `~/.codex/config.toml` | перезапуск |
| Claude Code | `claude-code` | `~/.claude.json` | `/mcp` или перезапуск |
| Gemini CLI | `gemini-cli` | `~/.gemini/settings.json` | `/mcp refresh` |
| Antigravity | `antigravity` | `~/.gemini/config/mcp_config.json` | `/mcp` Restart |
| Qwen Code | `qwen-code` | `~/.qwen/settings.json` | перезапуск / `qwen mcp approve` |
| VS Code | `vscode` | `%APPDATA%\Code\User\mcp.json` (`servers`) | MCP: List Servers → Restart |
| GitHub Copilot CLI | `copilot-cli` | `~/.copilot/mcp-config.json` | `/mcp` или новая сессия |
| Kiro | `kiro` | `~/.kiro/settings/mcp.json` | сохранение файла переподключает |

## Общий порядок для любого клиента

```powershell
cd "<repo>\bethesda-mod-translate"
python bethesda_translate.py setup --agent <id> --allowed-root "<папка_с_XML>"
python bethesda_translate.py doctor --agent <id>
```

Переподключите сервер способом из таблицы. В чате вызовите `bmt_engine_info` и проверьте `bmt_doctor` для своей игры. После обновления сравните схему поиска с [контрактом MCP](../../contracts/mcp_tools.md).

## Регистрация через клиент

Обычный `setup` уже устанавливает и навык, и сервер. Следующий вариант нужен, когда MCP настраивается отдельно. Для уже зарегистрированного сервера пропустите добавление. Перед изменением настроек сохраните резервную копию.

В PowerShell из папки актуальных исходников укажите свой клиент и корень XML. Пробный запуск проверяет поддержку флага до записи. Для дополнительного каталога work повторите `--allowed-root` с его путём.

```powershell
$client = "opencode"
$options = @("setup", "--agent", $client, "--skill-only", "--allowed-root", "D:\Mods", "--json")
$plan = python bethesda_translate.py @options --dry-run | ConvertFrom-Json
if (-not $plan.clients.$client.mcp_configs) { throw "Проверьте версию установщика и параметры запуска" }
$result = python bethesda_translate.py @options | ConvertFrom-Json
$entry = $result.clients.$client
if ($entry.status -ne "skill_installed") { throw "Навык не установлен. Проверьте результат setup" }
$serverArgs = @($entry.mcp_argv)
$entry.config_path
$entry.mcp_configs | ConvertTo-Json -Depth 10
```

`skill_installed` подтверждает только копирование файлов. В том же окне выполните **одну** команду из таблицы для выбранного клиента. Массив `@serverArgs` содержит абсолютный путь к движку и аргументы stdio.

| Клиент | Регистрация в пользовательском профиле |
|---|---|
| [OpenCode 2.x](https://opencode.ai/docs/mcp-servers/) | `opencode mcp add bethesda-mod-translate --global -- @serverArgs` |
| [Codex](https://developers.openai.com/codex/mcp/) | `codex mcp add bethesda_mod_translate -- @serverArgs` |
| [Claude Code](https://code.claude.com/docs/en/mcp) | `claude mcp add --scope user --transport stdio bethesda-mod-translate -- @serverArgs` |
| [Gemini CLI](https://geminicli.com/docs/tools/mcp-server/) | `gemini mcp add --scope user bethesda-mod-translate -- @serverArgs` |

Если версия CLI не поддерживает команду, добавьте только запись сервера в существующую секцию файла `$entry.config_path`. Для OpenCode 1.x с прямой схемой используйте `mcp_configs.v1`, для 2.x — `mcp_configs.v2`. Для Codex выведите `$entry.mcp_configs.toml` как текст. Для VS Code используйте `servers` из `mcp_configs.json`, для Antigravity, Qwen Code, Copilot CLI и Kiro — `mcpServers` из того же поля. Не заменяйте весь файл и не вставляйте обе схемы OpenCode.

Выполните `python bethesda_translate.py doctor --agent $client --json`. Переподключите сервер по таблице выше и вызовите `bmt_engine_info` в чате. Если рабочая папка переопределяет глобальные настройки, проверьте обе области.

## OpenCode: ветки 1.x и 2.x

- Проверьте версию через `opencode --version`. Установщик смотрит на структуру файла. Для `mcp.servers` он выбирает v2, для существующих прямых локальных записей `mcp.<name>` — v1. В пустом конфиге используется v2. Для чистого профиля 1.x с прямой схемой выберите `--skill-only` и фрагмент v1.
- JSONC с комментариями установщик не переписывает (`jsonc_comments_present`):
  добавьте сервер вручную по [MCP_SETUP.md](../MCP_SETUP.md).
- Навык загружается из `~/.agents/skills/bethesda-mod-translate` (общий корень
  совместимости) и/или `~/.config/opencode/skills/...`; doctor проверяет оба.
- Если инструментов нет после перезапуска — см. раздел «В чате нет `bmt_*`» в
  [INSTALL.md](../../INSTALL.md).

## Остальные клиенты

- **Codex (TOML):** сервер `bethesda_mod_translate`, секция
  `[mcp_servers.bethesda_mod_translate]`.
- **Claude / Gemini / Qwen / Antigravity / Kiro:** JSON `mcpServers` с
  `command`/`args`; у Antigravity и Kiro поле `type` не используется.
- **VS Code:** классический `mcp.json` использует верхний ключ `servers` и
  `type:"stdio"`; это отличается от `mcpServers` у Copilot CLI.
- **Copilot CLI:** `mcpServers` с `type:"local"` и `tools:["*"]`; проектные
  `.mcp.json` требуют доверия папки.

Точные пути на машине и статус проверки документацией — в [CLIENTS.md](../CLIENTS.md).

## Проверка после установки

```powershell
python bethesda_translate.py doctor --json
python bethesda_translate.py mcp --stdio --allowed-root "D:\Mods"   # для клиента JSON-RPC
```

Автоматические проверки: `tests/test_set_p0.py` (setup/doctor/probe),
`tests/test_set15_lifecycle.py` (repair/upgrade/remove),
`tests/test_set18_clients.py` (пять новых адаптеров),
`tests/test_set20_install_matrix.py` (изоляция и сбои). Живой вызов в каждом
клиенте после перезапуска — SET-14 и SET-23.
