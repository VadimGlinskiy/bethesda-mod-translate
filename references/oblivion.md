# 1C Oblivion (`--game oblivion` / `obl`)

- **Кодировка:** cp1251
- **Разрешено:** обычные ASCII-кавычки и дефис
- **Запрещено:** `ё`, `Ё`, `«»`, `—`, `–`, `…`
- **BDD:** `D:\Projects\skills\oblivion-mod-translator\data\bdd.sqlite`
- **Репозиторий-движок:** `D:\Projects\skills\oblivion-mod-translator`
- **Скрипты:** `SCPT.SCDA`, `SCTX` — только для чтения.
- **QA после `finalize`:**
  ```powershell
  modqa check "<out.xml>" --profile oblivion --bdd "D:\Projects\skills\oblivion-mod-translator\data\bdd.sqlite" --report json --output "<work>\qa.json" --quiet
  ```
