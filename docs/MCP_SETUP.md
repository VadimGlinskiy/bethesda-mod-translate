# Подключение локального MCP-сервера `bethesda-mod-translate` (`WM-09`)

Один MCP-сервер обслуживает **все 6 игр Bethesda** (`skyrim`, `fallout4`, `fallout3`, `vegas`, `oblivion`, `morrowind`). Профиль игры передаётся явно в `bmt_project_open` / `bmt_project_inspect`.

## 1. Регистрация в клиентах

### Codex (`~/.codex/config.toml`)
```toml
[mcp_servers.bethesda_mod_translate]
command = "python"
args = [
  "D:\\Projects\\skills\\bethesda-mod-translate\\bethesda_translate.py",
  "mcp",
  "--stdio",
  "--allowed-root",
  "D:\\Projects\\ESP",
  "--allowed-root",
  "D:\\Projects\\skills\\bethesda-mod-translate\\work",
]
```
*(Если папки `work/` лежат отдельно от каталога с XML, добавляйте второй `--allowed-root` — без него MCP отклонит обращение к рабочей папке. Для portable EXE замените `command` на `D:\\Projects\\skills\\bethesda-mod-translate\\dist\\bethesda-translate\\bethesda-translate.exe` и уберите путь к `.py` из `args`.)*

### Универсальный JSON (`mcpServers`)
```json
{
  "mcpServers": {
    "bethesda-mod-translate": {
      "command": "python",
      "args": [
        "D:\\Projects\\skills\\bethesda-mod-translate\\bethesda_translate.py",
        "mcp",
        "--stdio",
        "--allowed-root",
        "D:\\Projects\\ESP",
        "--allowed-root",
        "D:\\Projects\\skills\\bethesda-mod-translate\\work"
      ]
    }
  }
}
```

## 2. Проверка, обновление и удаление

- **Диагностика (без клиента):** `python D:\Projects\skills\bethesda-mod-translate\bethesda_translate.py worker --stdio` (или `tests/test_wm07_mcp.py`). Наличие EXE само по себе **не** означает регистрацию в клиенте — проверяйте наличие инструментов `bmt_*` в текущей сессии.
- **Повторная настройка:** меняйте только секцию `bethesda_mod_translate` / `"bethesda-mod-translate"`, не трогая остальные серверы.
- **Удаление интеграции:** удалите только секцию конфигурации; папки `--work` и `bdd.sqlite` не затрагиваются.

## 3. Безопасный переход MCP ↔ CLI после обрыва

1. Для **нового** проекта сначала выполните `python bethesda_translate.py --game <game> start "<mod.xml>" --work "<work>"` (MCP открывает существующую папку `work`).
2. Для **просмотра** открывайте проект с `read_only: true` (`bmt_task_next` в этом режиме заблокирован). Для **перевода** открывайте с `read_only: false` и явно передавайте `game`.
3. Вызовите `bmt_operation_status(op_id=...)` (или `progress`), чтобы убедиться, принята ли последняя задача.
4. **Не** запускайте `prepare` повторно и **не** запрашивайте вторую задачу вместо потерянного ответа.
5. Переключайте транспорт (`mcp` ↔ `cli`) только после сверки `state/project.sqlite` и `state/worker_ops.json`.
6. В режиме агента (`agent`) транспорт никогда не обращается к внешним облачным моделям или провайдерам.
