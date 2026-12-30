# Skyrim RU (`--game skyrim` / `sky` / `sse`)

- **Кодировка:** UTF-8
- **Разрешено:** `«»`
- **Запрещено:** `ё`, `Ё`, `—`, `–`, `…`
- **BDD:** `data/skyrim/bdd.sqlite` (архив в репо: `data/skyrim/BDD_SkyrimSE_EN-RU.xml.gz`)
- **Скрипты:** поля `SCTX` (`INFO`, `PERK`, `QUST`, `REFR`, `SCPT`, `TERM`) — только для чтения.
- **QA после `finalize`:**
  ```powershell
  modqa check "<out.xml>" --profile skyrim --bdd "<repo>\data\skyrim\bdd.sqlite" --report json --output "<work>\qa.json" --quiet
  ```
