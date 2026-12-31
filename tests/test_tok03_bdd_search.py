"""TOK-03: exact-first, context-aware, wildcard-safe BDD search.

Synthetic databases cover ordering and edge cases deterministically; the real
Oblivion BDD (present in this repository's data/ directory, like SET-11) covers
the acceptance queries from UNIFIED_TASKS.md.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from translator.bdd_store import search_bdd_rows
from translator.game_profiles import load_profiles_json
from translator.text_utils import norm_text
from translator.worker import WorkerServer

REPO_ROOT = Path(__file__).resolve().parents[1]
OBLIVION_DB = REPO_ROOT / "data" / "oblivion" / "bdd.sqlite"


def _make_bdd(path: Path, rows: list[tuple[str, str, str, str, str]]) -> Path:
    """rows: (grup, champ, edid, orig, trad)."""
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE bdd (grup TEXT, champ TEXT, edid TEXT, orig TEXT, "
        "orig_norm TEXT, orig_lower TEXT, trad TEXT)"
    )
    conn.execute("CREATE INDEX idx_lower ON bdd(orig_lower)")
    for grup, champ, edid, orig, trad in rows:
        conn.execute(
            "INSERT INTO bdd VALUES (?,?,?,?,?,?,?)",
            (grup, champ, edid, orig, norm_text(orig), orig.lower(), trad),
        )
    conn.commit()
    conn.close()
    return path


SYNTH_ROWS = [
    ("DIAL", "FULL", "", "Imperial City", "Имперский город"),
    ("ACTI", "FULL", "", "The Imperial City", "Имперский город (объект)"),
    ("BOOK", "DESC", "",
     "<font>Some long book where the words Imperial City appear in a sentence "
     "and keep going with lots of unrelated lore text to make this row heavy.</font>",
     "Длинная книга с упоминанием Имперского города."),
    ("CLAS", "FULL", "", "Spellsword", "Воин-маг"),
    ("CLAS", "FULL", "", "Guard", "Стражник"),
    ("FACT", "FNAM", "", "Guard", "Стражница"),
    ("SPEL", "FULL", "", "Guard", "Охрана"),
    ("NPC_", "FULL", "", "Guardsman", "Гвардеец"),
    ("WEAP", "FULL", "", "100% Iron", "Железо 100%"),
    ("WEAP", "FULL", "", "1000 Iron Sword", "Железный меч 1000"),
    ("ARMO", "FULL", "", "Iron_Sword", "Железный меч (код)"),
    ("ARMO", "FULL", "", "Iron Sword", "Железный меч"),
]


class Tok03SyntheticSearchTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.db = _make_bdd(Path(self._td.name) / "bdd.sqlite", SYNTH_ROWS)

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_exact_record_ranks_before_long_phrase(self) -> None:
        res = search_bdd_rows(self.db, "Imperial City", limit=10)
        self.assertEqual(res["status"], "ready")
        self.assertGreaterEqual(res["tiers"]["exact"] + res["tiers"]["context_exact"], 1)
        first = res["matches"][0]
        self.assertEqual((first["grup"], first["champ"]), ("DIAL", "FULL"))
        self.assertEqual(first["trad"], "Имперский город")
        self.assertIn(first["match_tier"], ("exact", "context_exact"))
        # The long BOOK phrase hit must sink below the short exact/name rows.
        positions = {(m["grup"], m["champ"]): i for i, m in enumerate(res["matches"])}
        self.assertLess(positions[("DIAL", "FULL")], positions[("BOOK", "DESC")])

    def test_context_grup_champ_ranks_first_and_keeps_variants(self) -> None:
        res = search_bdd_rows(self.db, "Guard", limit=10, grup="FACT", champ="FNAM")
        self.assertEqual(res["matches"][0]["grup"], "FACT")
        self.assertEqual(res["matches"][0]["champ"], "FNAM")
        self.assertEqual(res["matches"][0]["match_tier"], "context_exact")
        # Ambiguity preserved: all three exact context variants returned.
        pairs = {(m["grup"], m["champ"]) for m in res["matches"] if m["match_tier"] in ("exact", "context_exact")}
        self.assertIn(("CLAS", "FULL"), pairs)
        self.assertIn(("FACT", "FNAM"), pairs)
        self.assertIn(("SPEL", "FULL"), pairs)
        translations = {m["trad"] for m in res["matches"] if (m["grup"], m["champ"]) in pairs}
        self.assertEqual(len(translations), 3)

    def test_limit_applied_after_priority(self) -> None:
        res = search_bdd_rows(self.db, "Guard", limit=2)
        self.assertEqual(len(res["matches"]), 2)
        self.assertTrue(all(m["match_tier"] in ("exact", "context_exact") for m in res["matches"]))
        self.assertGreaterEqual(res["candidate_total"], 4)  # 3 exact + Guardsman substring
        self.assertTrue(res["truncated"])

    def test_like_wildcards_are_literal(self) -> None:
        pct = search_bdd_rows(self.db, "100%", limit=10)
        origs = [m["orig"] for m in pct["matches"]]
        self.assertTrue(any("100%" in o for o in origs))
        self.assertFalse(any("1000" in o for o in origs), origs)

        under = search_bdd_rows(self.db, "Iron_Sword", limit=10)
        u_origs = [m["orig"] for m in under["matches"]]
        self.assertIn("Iron_Sword", u_origs)
        self.assertNotIn("Iron Sword", u_origs)

    def test_missing_and_error_statuses_distinct(self) -> None:
        missing = search_bdd_rows(Path(self._td.name) / "nope.sqlite", "Iron")
        self.assertEqual(missing["status"], "missing")
        self.assertEqual(missing["matches"], [])

        corrupt = Path(self._td.name) / "corrupt.sqlite"
        corrupt.write_bytes(b"not a sqlite database")
        bad = search_bdd_rows(corrupt, "Iron")
        self.assertEqual(bad["status"], "error")
        self.assertIn("error", bad)

    def test_empty_query(self) -> None:
        res = search_bdd_rows(self.db, "   ", limit=10)
        self.assertEqual(res["status"], "empty_query")


@unittest.skipUnless(OBLIVION_DB.is_file(), "real Oblivion BDD not present")
class Tok03RealOblivionTests(unittest.TestCase):
    def test_acceptance_terms(self) -> None:
        ic = search_bdd_rows(OBLIVION_DB, "Imperial City", limit=10)
        self.assertEqual(ic["status"], "ready")
        self.assertEqual((ic["matches"][0]["grup"], ic["matches"][0]["champ"]), ("DIAL", "FULL"))
        self.assertIn("Имперск", ic["matches"][0]["trad"])

        sw = search_bdd_rows(OBLIVION_DB, "Spellsword", limit=10)
        self.assertEqual((sw["matches"][0]["grup"], sw["matches"][0]["champ"]), ("CLAS", "FULL"))
        self.assertEqual(sw["matches"][0]["trad"], "Воин-маг")

        guard = search_bdd_rows(OBLIVION_DB, "Guard", limit=20)
        exact_guard = [m for m in guard["matches"] if m["match_tier"] in ("exact", "context_exact")]
        self.assertGreaterEqual(len(exact_guard), 3)
        self.assertGreaterEqual(len({m["trad"] for m in exact_guard}), 2)

        # No exact row for Iron: phrase/substring fallback must stay useful.
        iron = search_bdd_rows(OBLIVION_DB, "Iron", limit=10)
        self.assertEqual(iron["status"], "ready")
        self.assertTrue(iron["matches"])

    def test_worker_lookup_wires_context_and_status(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wd = root / "work"
            (wd / "state").mkdir(parents=True)
            xml = root / "m.xml"
            xml.write_bytes(b"<DocumentElement/>")
            (wd / "manifest.json").write_text(
                json.dumps({
                    "game": "oblivion",
                    "project_id": "tok03_p1",
                    "source_xml_sha256": hashlib.sha256(xml.read_bytes()).hexdigest(),
                }),
                encoding="utf-8",
            )
            srv = WorkerServer(profiles=load_profiles_json())
            srv.service.open_project(wd, xml_path=xml, game="oblivion", read_only=True)
            res = srv._glossary_lookup({
                "query": "Spellsword", "source": "bdd", "limit": 10,
                "grup": "CLAS", "champ": "FULL",
            })
            self.assertEqual(res["bdd_status"], "ready")
            self.assertEqual(res["matches"][0]["grup"], "CLAS")
            self.assertEqual(res["matches"][0]["match_tier"], "context_exact")


if __name__ == "__main__":
    unittest.main()
