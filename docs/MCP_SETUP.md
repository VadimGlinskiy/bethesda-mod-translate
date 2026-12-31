# Подключение локального MCP-сервера `bethesda-mod-translate` (`WM-09`)

MCP-сервер **обязателен** для перевода через агентов (CLI остаётся только для служебных команд и явного ручного режима). Один сервер обслуживает **все 6 игр Bethesda** (`skyrim`, `fallout4`, `fallout3`, `vegas`, `oblivion`, `morrowind`). Профиль игры передаётся явно в `bmt_project_start` / `bmt_project_open` / `bmt_project_inspect`.

## 1. Автоматическая установка и диагностика (`setup` / `doctor`)

Рекомендуемый способ — встроенный установщик (копирует самодостаточный комплект навыка, делает резервную копию конфига, регистрирует MCP и проверяет `initialize` + `tools/list` + `bmt_engine_info` + `bmt_doctor`):

```powershell
python <path_to_repo>\bethesda_translate.py setup --list --json
python <path_to_repo>\bethesda_translate.py setup --agent <opencode|codex|claude-code|gemini-cli> --allowed-root "<path_to_xml_dir>" --dry-run --json
python <path_to_repo>\bethesda_translate.py setup --agent <opencode|codex|claude-code|gemini-cli> --allowed-root "<path_to_xml_dir>" --json
python <path_to_repo>\bethesda_translate.py doctor --agent <opencode|codex|claude-code|gemini-cli> --json
```

Поддерживаемые P0-клиенты: `opencode` (автоопределение схем 1.x и 2.x), `codex`, `claude-code`, `gemini-cli`.

## 2. Ручная регистрация в клиентах

### Claude Code (`~/.claude.json`) и Gemini CLI (`~/.gemini/settings.json`)
Используется универсальный формат `mcpServers` (см. секцию ниже).

### Codex (`~/.codex/config.toml`)
```toml
[mcp_servers.bethesda_mod_translate]
command = "python"
args = [
  "<path_to_repo>\\bethesda_translate.py",
  "mcp",
  "--stdio",
  "--allowed-root",
  "<path_to_xml_dir>",
]
```
*(Каталог `<repo>\work` добавляется в `allowed_roots` автоматически. Если рабочие папки лежат отдельно, добавьте второй `--allowed-root "<path_to_work>"`. Для portable EXE замените `command` на `<path_to_repo>\dist\bethesda-translate\bethesda-translate.exe` и уберите путь к `.py` из `args`.)*

### OpenCode (`opencode.json` или `~/.config/opencode/opencode.json`)
```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "bethesda-mod-translate": {
        "type": "local",
        "command": [
          "python",
          "<path_to_repo>\\bethesda_translate.py",
          "mcp",
          "--stdio",
          "--allowed-root",
          "<path_to_xml_dir>"
        ]
      }
    }
  }
}
```
*(В старых минорных версиях OpenCode сервер указывается напрямую в `mcp["bethesda-mod-translate"]` без вложенного `servers`. Для portable EXE замените первые два элемента `command` на `"<path_to_repo>\\dist\\bethesda-translate\\bethesda-translate.exe"`.)*

### Antigravity (`~/.gemini/antigravity/mcp_config.json`) и универсальный JSON (`mcpServers`)
```json
{
  "mcpServers": {
    "bethesda-mod-translate": {
      "command": "python",
      "args": [
        "<path_to_repo>\\bethesda_translate.py",
        "mcp",
        "--stdio",
        "--allowed-root",
        "<path_to_xml_dir>"
      ]
    }
  }
}
```

## 2. Проверка, обновление и удаление

- **Диагностика (без клиента):** `python <path_to_repo>\bethesda_translate.py worker --stdio` (или `tests/test_wm07_mcp.py`). Наличие EXE само по себе **не** означает регистрацию в клиенте — проверяйте наличие инструментов `bmt_*` в текущей сессии.
- **Повторная настройка:** меняйте только секцию `bethesda_mod_translate` / `"bethesda-mod-translate"`, не трогая остальные серверы.
- **Удаление интеграции:** удалите только секцию конфигурации; папки `--work` и `bdd.sqlite` не затрагиваются.

## 3. Безопасный переход MCP ↔ CLI после обрыва

1. Для **нового** проекта используйте `bmt_project_start(game="<game>", xml_path="<mod.xml>", work_dir="<work>")` прямо через MCP.
2. Для **просмотра** открывайте проект с `read_only: true` (`bmt_task_next` в этом режиме заблокирован). Для **перевода** открывайте с `read_only: false` и явно передавайте `game`.
3. Вызовите `bmt_operation_status(op_id=...)` (или `progress`), чтобы убедиться, принята ли последняя задача.
4. **Не** запускайте `prepare` повторно и **не** запрашивайте вторую задачу вместо потерянного ответа.
5. Переключайте транспорт (`mcp` ↔ `cli`) только после сверки `state/project.sqlite` и `state/worker_ops.json` (если пользователь явно запросил CLI).
6. В режиме агента (`agent`) транспорт никогда не обращается к внешним облачным моделям или провайдерам.
