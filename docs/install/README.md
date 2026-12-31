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

## OpenCode: ветки 1.x и 2.x

- Схема определяется автоматически: наличие `mcp.servers` — v2, иначе v1
  (запись `mcp.<name>` с `command`-массивом).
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
