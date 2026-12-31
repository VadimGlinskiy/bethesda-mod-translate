"""TOK-11 benchmark on real Oblivion BDD (51k rows): idx_lower vs LIKE vs temp FTS5.

Leaves the source bdd.sqlite completely untouched; FTS5 is built in a temp dir.
Reports build time, disk size, and query latencies only (no game text saved).
"""
from __future__ import annotations

import json
import platform
import sqlite3
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OBL_BDD = ROOT / "data" / "oblivion" / "bdd.sqlite"


def _has_fts5() -> bool:
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
        return True
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def main() -> int:
    has_fts5 = _has_fts5()
    if not OBL_BDD.is_file():
        print("Oblivion BDD not found:", OBL_BDD)
        return 1

    queries_exact = ["spellsword", "imperial city", "guard", "open", "iron dagger"]
    queries_sub = ["iron", "silver", "daedric", "potion", "key"]

    src = sqlite3.connect(f"{OBL_BDD.resolve().as_uri()}?mode=ro", uri=True)
    row_count = int(src.execute("SELECT COUNT(*) FROM bdd").fetchone()[0])

    t0 = time.perf_counter()
    for q in queries_exact:
        src.execute("SELECT grup, champ, edid, orig, trad FROM bdd WHERE orig_lower = ?", (q,)).fetchall()
    exact_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    t0 = time.perf_counter()
    for q in queries_sub:
        src.execute("SELECT grup, champ, edid, orig, trad FROM bdd WHERE orig_lower LIKE ? LIMIT 1000", (f"%{q}%",)).fetchall()
    like_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    fts_info: dict[str, object] = {"available": has_fts5}
    if has_fts5:
        with tempfile.TemporaryDirectory(prefix="tok11_fts_") as td:
            fts_path = Path(td) / "fts.sqlite"
            dst = sqlite3.connect(str(fts_path))
            t0 = time.perf_counter()
            dst.execute("CREATE VIRTUAL TABLE bdd_fts USING fts5(orig, trad, tokenize='unicode61')")
            rows = src.execute("SELECT orig, trad FROM bdd").fetchall()
            dst.executemany("INSERT INTO bdd_fts(orig, trad) VALUES (?, ?)", rows)
            dst.commit()
            build_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            size_bytes = fts_path.stat().st_size

            t0 = time.perf_counter()
            for q in queries_sub:
                dst.execute("SELECT orig, trad FROM bdd_fts WHERE bdd_fts MATCH ? LIMIT 1000", (f'"{q}"',)).fetchall()
            fts_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            dst.close()
            fts_info.update({
                "build_ms": build_ms,
                "index_size_bytes": size_bytes,
                "index_size_mb": round(size_bytes / (1024 * 1024), 2),
                "query_5x_ms": fts_ms,
            })

    src.close()
    report = {
        "schema_version": 1,
        "date": "2026-12-31",
        "python": platform.python_version(),
        "corpus": "oblivion_bdd",
        "row_count": row_count,
        "source_db_bytes": OBL_BDD.stat().st_size,
        "idx_lower_exact_5x_ms": exact_ms,
        "like_contains_5x_ms": like_ms,
        "fts5": fts_info,
    }
    out = ROOT / "reports" / "tok11_bdd_search_bench.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"TOK11_SAVED: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
