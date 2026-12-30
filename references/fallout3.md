# 1C Fallout 3 (`--game fallout3` / `fo3`)

- **Кодировка:** cp1251
- **Разрешено:** `ё`, `Ё`, `—`, `–`, `…`
- **Запрещено:** `«»`
- **BDD:** `D:\Projects\skills\follaut3-mod-translator\data\bdd.sqlite` *(опечатка имени папки на диске сохранена)*
- **Репозиторий-движок:** `D:\Projects\skills\follaut3-mod-translator`
- **Скрипты:** поля `SCTX` — только для чтения.
- **QA после `finalize`:**
  ```powershell
  modqa check "<out.xml>" --profile fallout3 --bdd "D:\Projects\skills\follaut3-mod-translator\data\bdd.sqlite" --report json --output "<work>\qa.json" --quiet
  ```
