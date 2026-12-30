# 1C Fallout: New Vegas (`--game vegas` / `fnv`)

- **Кодировка:** cp1251
- **Разрешено:** `ё`, `Ё`, `«»`, `—`, `–`, `…` (в рамках cp1251)
- **Запрещено:** нет (кроме символов вне cp1251)
- **BDD:** `D:\Projects\skills\vegas-mod-translator\data\bdd.sqlite`
- **Репозиторий-движок:** `D:\Projects\skills\vegas-mod-translator`
- **Скрипты:** поля `SCTX` — только для чтения.
- **QA после `finalize`:**
  ```powershell
  modqa check "<out.xml>" --profile vegas --bdd "D:\Projects\skills\vegas-mod-translator\data\bdd.sqlite" --report json --output "<work>\qa.json" --quiet
  ```
