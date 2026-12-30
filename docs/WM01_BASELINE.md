# WM-01 · Базовые замеры и методика (эталон для `WM-12`)

Дата: `2026-12-30`
Скрипт: `scripts/bench_wm01.py` (сырой JSON: `work/wm01_baseline.json`)
Среда: Windows 11 (`10.0.26100`), Python `3.15.2`, `core_version: "2.0.0"`, профиль `fallout4`
Фикстура: синтетический XML (2 реплики диалога `INFO.NAM1`, термин `MISC.FULL`, длинная книга `BOOK.DESC`, скрипт `INFO.SCTX`, фиксированный ответ, **0** вызовов LLM).
`LondonWorldSpace_AC4EA662.xml` (`40.81 MB`): доступен на диске (для сравнительного прогона в `WM-12`).

## Сравнение `python_source` vs `portable_exe` (`dist/bethesda-translate/bethesda-translate.exe`)

| Шаг | `python_source` | `portable_exe` |
|---|---:|---:|
| `--list-games` | `69.0 ms` | `145.7 ms` |
| `--game fallout4 --info` | `66.6 ms` | `108.1 ms` |
| `start` | `1 512.2 ms` | `1 690.9 ms` |
| `progress` | `220.1 ms` | `211.0 ms` |
| `next-task --pack-scenes --inline` | `2 110.9 ms` | `1 936.2 ms` |
| `submit-task --next` (1 задача) | `2 139.4 ms` | `2 302.0 ms` |
| `finalize --dry-run` (`rc=0`) | `247.5 ms` | `242.1 ms` |
| `finalize` (`rc=1`, остались задачи книги/термина) | `313.8 ms` | `308.6 ms` |
| **Запусков процессов** | **`8`** | **`8`** |
| **Суммарный оверхед CLI** | **`6 679.5 ms`** | **`6 944.6 ms`** |

## Выводы для `WM-02`–`WM-12`
1. **Главная точка экономии:** `next-task` (`~1.9–2.1 s`) и `submit-task --next` (`~2.1–2.3 s`) каждый раз запускают новый процесс, импортируют модули и заново открывают SQLite/BDD. Постоянный `worker --stdio` / MCP должен сократить это время в разы.
2. **Побочный найденный дефект (для `WM-03`):** в `portable_exe` (PyInstaller) stdout выводит байты `cp1251` (`0xb8` = `ё`) вместо UTF-8, даже при `PYTHONUTF8=1` — нужно явно вызывать `sys.stdout.reconfigure(encoding="utf-8")` на старте `bethesda_translate.py`.
3. **Учёт модулей в `manifest.json`:** `core_modules_count: 0` (ключ списка модулей отличается от `modules`).
