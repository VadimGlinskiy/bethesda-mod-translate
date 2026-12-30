# Skyrim RU (`--game skyrim` / `sky` / `sse`)

- **Кодировка:** UTF-8
- **Разрешено:** `«»`
- **Запрещено:** `ё`, `Ё`, `—`, `–`, `…`
- **BDD:** `D:\Projects\skills\skyrim-mod-translator\data\bdd.sqlite`
- **Репозиторий-движок:** `D:\Projects\skills\skyrim-mod-translator`
- **Скрипты:** поля `SCTX` / неподдерживаемые поля скриптов — только для чтения.
- **QA после `finalize`:**
  ```powershell
  modqa check "<out.xml>" --profile skyrim --bdd "D:\Projects\skills\skyrim-mod-translator\data\bdd.sqlite" --report json --output "<work>\qa.json" --quiet
  ```
