# Fallout 4 RU (`--game fallout4` / `fo4`)

- **Кодировка:** UTF-8
- **Разрешено:** `ё`, `Ё`, `«»`, `—`, `–`, `…`
- **Запрещено:** нет
- **BDD:** `data/fallout4/bdd.sqlite` (архив в репо: `data/fallout4/BDD_Fallout4_EN-RU.xml.gz`)
- **Скрипты:** поля `SCTX` (`INFO`, `PERK`, `QUST`, `REFR`, `SCPT`, `TERM`) — только для чтения; берегите теги `[pagebreak]`, `%var%`, `<font>`.
- **QA после `finalize`:**
  ```powershell
  modqa check "<out.xml>" --profile fallout4 --bdd "<repo>\data\fallout4\bdd.sqlite" --report json --output "<work>\qa.json" --quiet
  ```
