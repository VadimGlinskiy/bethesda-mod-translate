# 1C/Akella Morrowind (`--game morrowind` / `mw`)

- **Кодировка:** cp1251
- **Разрешено:** `ё`, `Ё`, `«»`
- **Запрещено:** `—`, `–`, `…`
- **BDD:** `D:\Projects\skills\morrowind-mod-translator\data\bdd.sqlite`
- **Репозиторий-движок:** `D:\Projects\skills\morrowind-mod-translator`
- **Скрипты:** `INFO.SCTX`, `INFO.BNAM`, `INFO.SCVR` — только для чтения.
- **QA после `finalize`:**
  ```powershell
  modqa check "<out.xml>" --profile morrowind --bdd "D:\Projects\skills\morrowind-mod-translator\data\bdd.sqlite" --report json --output "<work>\qa.json" --quiet
  ```
