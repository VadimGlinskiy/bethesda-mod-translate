# WM-12 · Итоговый отчёт об экономии и выпуске `bethesda-mod-translate`

Дата: `2026-12-30`
Бинарник: `dist/bethesda-translate/bethesda-translate.exe` (PyInstaller, zero extra MCP deps)
Базовый эталон: [WM01_BASELINE.md](WM01_BASELINE.md)

## Сравнение транспортов (собранный `bethesda-translate.exe`)

| Транспорт | Процессов | Вызовов | Холодный старт | Тёплые вызовы (итого) | Средн. на тёплый вызов | Всего |
|---|---:|---:|---:|---:|---:|---:|
| CLI (`WM-01`, `python_source`) | `8` | `8` | `69.0 ms` | — | `~211–2 139 ms` | `6 679.5 ms` |
| CLI (`WM-01`, `portable_exe`) | `8` | `8` | `145.7 ms` | — | `~211–2 302 ms` | `6 944.6 ms` |
| **`worker --stdio` (EXE)** | **`1`** | **`16`** | **`106.0 ms`** | **`9.2 ms`** (15 выз.) | **`0.61 ms`** | **`134.9 ms`** |
| **`mcp --stdio` (EXE)** | **`1`** | **`16`** | **`104.0 ms`** | **`8.8 ms`** (15 выз.) | **`0.59 ms`** | **`132.0 ms`** |

- **Кэш `worker` (`WM-05`):** на 10 повторных `progress` → `hits=9`, `misses=1`, `evictions=0`.
- **Стоимость схем MCP в контексте:** `tools/list` = **`2 713` байт** (~`700` токенов один раз за сессию).
- **Точка окупаемости:** постоянная сессия окупается уже со **2-го вызова** (`104 ms` старт против `108–211 ms` на каждый отдельный CLI-запуск).
- **Совместимость:** все 6 профилей (`skyrim`, `fallout4`, `fallout3`, `vegas`, `oblivion`, `morrowind`) работают в одном монорепозитории и одном EXE; резервный CLI полностью сохранён.
- **Документация:** [contracts/worker.md](../contracts/worker.md), [contracts/mcp_tools.md](../contracts/mcp_tools.md), [docs/MCP_SETUP.md](MCP_SETUP.md).
- **Тесты:** `python -m unittest discover -s tests -v` → **`Ran 35 tests in 14.614s — OK`**.
