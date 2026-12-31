"""TOK-03 acceptance measurement: old substring LIKE vs priority BDD search.

Measures the Oblivion acceptance terms from UNIFIED_TASKS.md and writes
reports/tok03_bdd_search.json. The report contains only sizes, counts, tiers
and GRUP/CHAMP metadata — never ORIGINAL/TRADUIT text (BDD content stays local).

Run:
    python scripts/bench_tok03_search.py
    python scripts/bench_tok03_search.py --game skyrim
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from translator.bdd_store import search_bdd_rows  # noqa: E402
from translator.game_profiles import load_profiles_json  # noqa: E402

TERMS = ["Imperial City", "Spellsword", "Open", "Guard", "Iron"]
LIMIT = 10


def _bytes(obj) -> int:
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def measure(db: Path, term: str) -> dict:
    ql = term.lower()

    # --- Old behaviour: raw substring LIKE, limit applied in SQL -------------
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0)
    t0 = time.perf_counter()
    old_rows = conn.execute(
        "SELECT grup, champ, orig, trad FROM bdd WHERE orig_lower LIKE ? LIMIT ?",
        (f"%{ql}%", LIMIT),
    ).fetchall()
    old_ms = (time.perf_counter() - t0) * 1000
    old_array = [
        {"grup": str(r[0] or ""), "champ": str(r[1] or ""),
         "orig": str(r[2] or ""), "trad": str(r[3] or "")}
        for r in old_rows
    ]
    old_result = {
        "query": ql, "source": "bdd", "matches": old_array,
        "total": len(old_array), "truncated": len(old_array) >= LIMIT,
    }

    # Exact single record size (the 101 B reference in the task).
    exact_row = conn.execute(
        "SELECT grup, champ, orig, trad FROM bdd WHERE orig_lower = ? LIMIT 1", (ql,)
    ).fetchone()
    exact_entry_bytes = _bytes({
        "grup": str(exact_row[0] or ""), "champ": str(exact_row[1] or ""),
        "orig": str(exact_row[2] or ""), "trad": str(exact_row[3] or ""),
    }) if exact_row else 0
    total_rows = conn.execute("SELECT COUNT(*) FROM bdd").fetchone()[0]
    conn.close()

    # --- New behaviour: priority tiers, limit after ordering ----------------
    t0 = time.perf_counter()
    new = search_bdd_rows(db, term, limit=LIMIT)
    new_ms = (time.perf_counter() - t0) * 1000
    new_array = new["matches"]
    new_result = {
        "query": new["query"], "source": "bdd", "matches": new_array,
        "total": new["total"], "truncated": new["truncated"],
        "bdd_status": new["status"], "tiers": new["tiers"],
        "candidate_total": new["candidate_total"],
    }

    first = new_array[0] if new_array else {}
    return {
        "term": term,
        "old": {
            "rows": len(old_array),
            "array_bytes": _bytes(old_array),
            "result_bytes": _bytes(old_result),
            "query_ms": round(old_ms, 2),
        },
        "new": {
            "rows": len(new_array),
            "array_bytes": _bytes(new_array),
            "result_bytes": _bytes(new_result),
            "query_ms": round(new_ms, 2),
            "candidate_total": new["candidate_total"],
            "tiers": new["tiers"],
            "truncated": new["truncated"],
            "first_grup": first.get("grup", ""),
            "first_champ": first.get("champ", ""),
            "first_tier": first.get("match_tier", ""),
        },
        "exact_entry_bytes": exact_entry_bytes,
        "bdd_total_rows": total_rows,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--game", default="oblivion")
    ap.add_argument("--out", default=str(ROOT / "reports" / "tok03_bdd_search.json"))
    args = ap.parse_args()

    profiles = load_profiles_json()
    meta = profiles["games"][args.game]
    db = Path(meta["bdd_path"])
    if not db.is_file():
        print(f"BDD not found: {db}", file=sys.stderr)
        return 2

    terms = TERMS if args.game == "oblivion" else TERMS[:3]
    results = [measure(db, t) for t in terms]
    report = {
        "task": "TOK-03",
        "date": "2026-12-31",
        "python": sys.version.split()[0],
        "game": args.game,
        "bdd_path": str(db),
        "limit": LIMIT,
        "note": "Sizes are UTF-8 JSON bytes; no ORIGINAL/TRADUIT text is included by design.",
        "terms": results,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"{'term':15s} {'old_arr':>9s} {'new_arr':>9s} {'old_res':>9s} {'new_res':>9s}  first")
    for r in results:
        print(
            f"{r['term']:15s} {r['old']['array_bytes']:9d} {r['new']['array_bytes']:9d} "
            f"{r['old']['result_bytes']:9d} {r['new']['result_bytes']:9d}  "
            f"{r['new']['first_grup']}.{r['new']['first_champ']} ({r['new']['first_tier']})"
        )
    print(f"report -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
