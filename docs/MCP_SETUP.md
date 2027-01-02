# Подключение MCP

Для перевода агентом нужен локальный сервер `bethesda-mod-translate`. Один процесс поддерживает шесть игр. Передавайте профиль в `bmt_project_start`, `bmt_project_open` и `bmt_project_inspect`. CLI доступен для обслуживания и явно запрошенного ручного режима.

## Установка и проверка

[Установщик](../INSTALL.md) настраивает девять клиентов. Идентификаторы и каталоги приведены в [таблице клиентов](CLIENTS.md). Пример для Codex из папки движка.

```powershell
python bethesda_translate.py setup --list --json
python bethesda_translate.py setup --agent codex --allowed-root "D:\Mods" --dry-run --json
python bethesda_translate.py setup --agent codex --allowed-root "D:\Mods" --json
python bethesda_translate.py doctor --agent codex --json
```

Проверьте регистрацию в `clients.codex` и ответ `server_probe`. Установщик проверяет `initialize`, `tools/list`, `bmt_engine_info` и `bmt_doctor`. После установки или обновления вызовите `bmt_server_restart`: сервер отправит ответ и переисполнит настроенный EXE, сохранив stdio-соединение. Активная сессия проекта сбрасывается; для точного существующего проекта используйте `bmt_resume`, который повторно откроет его и вернёт диагностику и прогресс. Снова вызовите `bmt_engine_info` и сверьте параметры с [контрактом](../contracts/mcp_tools.md). Если отсутствует `mode` у `bmt_glossary_lookup`, проверьте путь к EXE или скрипту и откройте новую сессию.

## Ручная регистрация в клиентах

Изменяйте только запись этого сервера. В примерах замените `C:\Python312\python.exe` и пути к скрипту и XML на свои абсолютные пути. В JSON и строках TOML с двойными кавычками экранируйте обратную косую черту. Каждый аргумент передавайте отдельным элементом массива.

### Claude Code (`~/.claude.json`) и Gemini CLI (`~/.gemini/settings.json`)
Используется универсальный формат `mcpServers` (см. секцию ниже).

### Codex (`~/.codex/config.toml`)
```toml
[mcp_servers.bethesda_mod_translate]
command = "C:\\Python312\\python.exe"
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
          "C:\\Python312\\python.exe",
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
*(В OpenCode 2.x используйте пример выше. В конфигурациях 1.x с прямым ключом `mcp.<name>` сервер указывается напрямую в `mcp["bethesda-mod-translate"]` без вложенного `servers`. Для portable EXE замените первые два элемента `command` на `"<path_to_repo>\\dist\\bethesda-translate\\bethesda-translate.exe"`.)*

### Antigravity (`~/.gemini/config/mcp_config.json`) и универсальный JSON (`mcpServers`)
```json
{
  "mcpServers": {
    "bethesda-mod-translate": {
      "command": "C:\\Python312\\python.exe",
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

## Обслуживание и восстановление

- Используйте `doctor --agent <id> --json`. Команда `worker --stdio` проверяет другой протокол и не подтверждает подключение MCP.
- Для ремонта, обновления и удаления следуйте [INSTALL.md](../INSTALL.md). Сохраняйте другие серверы, XML, work, базы и глоссарии.
- Новый проект создавайте через `bmt_project_start`. Существующий открывайте через `bmt_project_open` с явной игрой и `read_only=true` для просмотра или `false` для перевода. В режиме просмотра выдача заданий заблокирована.
- После обрыва вызовите `bmt_operation_status(op_id=...)` и `bmt_progress`. Журнал `worker_ops` хранится в `state/project.sqlite`. Старый `state/worker_ops.json` используется для миграции или резервного чтения. Не редактируйте журнал вручную.
- Не повторяйте `prepare` и не запрашивайте второе задание взамен потерянного ответа. Переключайтесь на ручной CLI только по явной просьбе пользователя и после сверки состояния. В режиме агента не обращайтесь к внешним облачным моделям.
