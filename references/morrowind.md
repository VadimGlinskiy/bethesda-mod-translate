# 1C/Akella Morrowind (`--game morrowind` / `mw`)

- **Кодировка:** cp1251
- **Разрешено:** `ё`, `Ё`, `«»`
- **Запрещено:** `—`, `–`, `…`
- **BDD:** `data/morrowind/bdd.sqlite` (архив в репо: `data/morrowind/BDD_Morrowind_EN-RU.xml.gz`)
- **Скрипты:** `INFO.SCTX`, `INFO.BNAM`, `INFO.SCVR` — только для чтения.
- **QA после `finalize`:**
  ```powershell
  modqa check "<out.xml>" --profile morrowind --bdd "<repo>\data\morrowind\bdd.sqlite" --report json --output "<work>\qa.json" --quiet
  ```
