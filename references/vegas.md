# 1C Fallout: New Vegas (`--game vegas` / `fnv`)

- **Кодировка:** cp1251
- **Разрешено:** `ё`, `Ё`, `«»`, `—`, `–`, `…` (в рамках cp1251)
- **Запрещено:** нет (кроме символов вне cp1251)
- **BDD:** `data/vegas/bdd.sqlite` (архив в репо: `data/vegas/BDD_FalloutNV_Eng-Rus.xml.gz`)
- **Скрипты:** поля `SCTX` (`INFO`, `PERK`, `QUST`, `REFR`, `SCPT`, `TERM`) — только для чтения.
- **QA после `finalize`:**
  ```powershell
  modqa check "<out.xml>" --profile vegas --bdd "<repo>\data\vegas\bdd.sqlite" --report json --output "<work>\qa.json" --quiet
  ```
