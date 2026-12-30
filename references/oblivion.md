# 1C Oblivion (`--game oblivion` / `obl`)

- **Кодировка:** cp1251
- **Разрешено:** обычные ASCII-кавычки и дефис
- **Запрещено:** `ё`, `Ё`, `«»`, `—`, `–`, `…`
- **BDD:** `data/oblivion/bdd.sqlite` (архив в репо: `data/oblivion/BDD_Oblivion_Eng-Rus.xml.gz`)
- **Скрипты:** `SCPT.SCDA`, `INFO.SCTX`, `QUST.SCTX`, `SCPT.SCTX` — только для чтения.
- **QA после `finalize`:**
  ```powershell
  modqa check "<out.xml>" --profile oblivion --bdd "<repo>\data\oblivion\bdd.sqlite" --report json --output "<work>\qa.json" --quiet
  ```
