# Fallout 4 RU (`--game fallout4` / `fo4`)

- **Кодировка:** UTF-8
- **Разрешено:** `ё`, `Ё`, `«»`, `—`, `–`, `…`
- **Запрещено:** нет
- **BDD:** `D:\Projects\skills\fallout4-mod-translator\data\bdd.sqlite`
- **Репозиторий-движок:** `D:\Projects\skills\fallout4-mod-translator`
- **Скрипты:** поля `SCTX` — только для чтения; берегите теги `[pagebreak]`, `%var%`, `<font>`.
- **QA после `finalize`:**
  ```powershell
  modqa check "<out.xml>" --profile fallout4 --bdd "D:\Projects\skills\fallout4-mod-translator\data\bdd.sqlite" --report json --output "<work>\qa.json" --quiet
  ```
