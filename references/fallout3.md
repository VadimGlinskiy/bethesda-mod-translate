# 1C Fallout 3 (`--game fallout3` / `fo3`)

- **Кодировка:** cp1251
- **Разрешено:** `ё`, `Ё`, `—`, `–`, `…`
- **Запрещено:** `«»`
- **BDD:** `data/fallout3/bdd.sqlite` (архив в репо: `data/fallout3/BDD_Fallout3_EN-RU.xml.gz`)
- **Скрипты:** поля `SCTX` (`INFO`, `PERK`, `QUST`, `REFR`, `SCPT`, `TERM`) — только для чтения.
- **QA после `finalize`:**
  ```powershell
  modqa check "<out.xml>" --profile fallout3 --bdd "<repo>\data\fallout3\bdd.sqlite" --report json --output "<work>\qa.json" --quiet
  ```
