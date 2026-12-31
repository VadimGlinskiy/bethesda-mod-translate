"""Tests for TOK-03 search modes, TOK-04..TOK-09 helpers, and TOK-10 parity."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from translator.bdd_store import search_bdd_rows
from translator.tok_helpers import (
    check_response_budget,
    compact_task_terms,
    compute_ruleset_id,
    expand_task_terms,
    extract_relevant_snippet,
    read_neighbor_context,
)
from translator.worker import WorkerServer


class TokP0Tests(unittest.TestCase):
    def _make_bdd(self, path: Path) -> Path:
        conn = sqlite3.connect(str(path))
        conn.execute(
            "CREATE TABLE bdd (grup TEXT, champ TEXT, edid TEXT, orig TEXT, orig_norm TEXT, orig_lower TEXT, trad TEXT)"
        )
        rows = [
            ("CLAS", "FULL", "Spellsword", "Spellsword", "Spellsword", "spellsword", "Воин-маг"),
            ("BOOK", "DESC", "Lore1", "The Spellsword wandered across Cyrodiil.", "The Spellsword wandered across Cyrodiil.", "the spellsword wandered across cyrodiil.", "Воин-маг странствовал по Сиродилу."),
            ("MISC", "FULL", "IronIngot", "Iron Ingot", "Iron Ingot", "iron ingot", "Железный слиток"),
            ("WEAP", "FULL", "IronSword", "Iron Sword", "Iron Sword", "iron sword", "Железный меч"),
        ]
        conn.executemany("INSERT INTO bdd VALUES (?,?,?,?,?,?,?)", rows)
        conn.execute("CREATE INDEX idx_lower ON bdd(orig_lower)")
        conn.commit()
        conn.close()
        return path

    def test_tok03_four_search_modes(self):
        with tempfile.TemporaryDirectory() as td:
            db = self._make_bdd(Path(td) / "bdd.sqlite")

            # auto stops before LIKE when exact hit exists
            r_auto = search_bdd_rows(db, "Spellsword", mode="auto")
            self.assertEqual(r_auto["status"], "ready")
            self.assertFalse(r_auto["fuzzy_executed"])
            self.assertEqual(r_auto["total"], 1)
            self.assertEqual(r_auto["matches"][0]["trad"], "Воин-маг")

            # auto falls back to fuzzy when no exact hit exists
            r_auto_fb = search_bdd_rows(db, "Iron", mode="auto")
            self.assertTrue(r_auto_fb["fuzzy_executed"])
            self.assertGreaterEqual(r_auto_fb["total"], 2)

            # exact returns zero substrings even when no exact hit exists
            r_exact = search_bdd_rows(db, "Iron", mode="exact")
            self.assertFalse(r_exact["fuzzy_executed"])
            self.assertEqual(r_exact["total"], 0)
            self.assertEqual(r_exact["status"], "ready")

            # examples & full include fuzzy rows even when exact hit exists
            r_ex = search_bdd_rows(db, "Spellsword", mode="examples")
            self.assertTrue(r_ex["fuzzy_executed"])
            self.assertGreaterEqual(r_ex["total"], 2)

            r_full = search_bdd_rows(db, "Spellsword", mode="full")
            self.assertTrue(r_full["fuzzy_executed"])
            self.assertGreaterEqual(r_full["total"], 2)

            with self.assertRaises(ValueError):
                search_bdd_rows(db, "Spellsword", mode="bogus")

    def test_tok04_snippet_preserves_markers_and_short_entries(self):
        short = extract_relevant_snippet("Imperial City", "Imperial")
        self.assertFalse(short["truncated"])
        self.assertEqual(short["snippet"], "Imperial City")

        long_text = (
            "First introductory sentence about nothing. "
            "Then the hero found the [[T0]]Golden Key[[T1]] near the tower! "
            "Final closing sentence with extra filler words. " * 4
        )
        snip = extract_relevant_snippet(long_text, "Golden Key", max_chars=120, source="book")
        self.assertTrue(snip["truncated"])
        self.assertIn("Golden Key", snip["snippet"])
        self.assertIn("[[T0]]", snip["snippet"])
        self.assertIn("[[T1]]", snip["snippet"])
        self.assertEqual(len(snip["evidence_id"]), 12)

    def test_tok05_response_budget_preserves_targets(self):
        payload = {
            "task_id": "t1",
            "targets": {"1": "Keep me", "2": "Keep me too"},
            "examples": ["x" * 2000],
        }
        res = check_response_budget(payload, max_bytes=300)
        self.assertTrue(res["within_budget"])
        self.assertEqual(res["omitted"], ["examples"])
        self.assertEqual(res["payload"]["targets"], payload["targets"])

    def test_tok06_attach_inline_respects_explicit_omission(self):
        with tempfile.TemporaryDirectory() as td:
            tf = Path(td) / "task.json"
            tf.write_text(json.dumps({"targets": {"1": "Huge text"}}), encoding="utf-8")
            ws = WorkerServer()
            # Explicit over_mcp_limit must NOT be re-read
            res = {"data": {"task_id": "t1", "task_file": str(tf), "inline_omitted": True, "inline_reason": "over_mcp_limit"}}
            out = ws._attach_inline_task_payload(res)
            self.assertNotIn("task_payload", out["data"])

            # CLI 8KB stdout omission (without over_mcp_limit) MUST still be attached for MCP!
            res_cli = {"data": {"task_id": "t1", "task_file": str(tf), "inline_omitted": True}}
            out_cli = ws._attach_inline_task_payload(res_cli)
            self.assertEqual(out_cli["data"]["task_payload"]["targets"]["1"], "Huge text")
            self.assertNotIn("inline_omitted", out_cli["data"])

            res2 = {"data": {"task_id": "t1", "task_file": str(tf)}}
            out2 = ws._attach_inline_task_payload(res2)
            self.assertEqual(out2["data"]["task_payload"]["targets"]["1"], "Huge text")

    def test_tok07_ruleset_id_deterministic_and_sensitive(self):
        r1 = compute_ruleset_id("skyrim", "dialogue", "No ё")
        r2 = compute_ruleset_id("skyrim", "dialogue", "No ё")
        r3 = compute_ruleset_id("fallout4", "dialogue", "No ё")
        r4 = compute_ruleset_id("skyrim", "book", "No ё")
        self.assertEqual(r1, r2)
        self.assertNotEqual(r1, r3)
        self.assertNotEqual(r1, r4)

    def test_tok08_compact_expand_terms_lossless_round_trip(self):
        target_terms = {str(i): {"Iron Key": "Железный ключ", "Whiterun": "Вайтран"} for i in range(1, 21)}
        # Add homonym override on target 20
        target_terms["20"]["Guard"] = "Стражник"
        target_terms["1"]["Guard"] = "Охрана"
        target_terms["3"] = {}
        orig = {"task_id": "t_dedup", "terms": {}, "target_terms": target_terms}
        compact = compact_task_terms(orig)
        self.assertEqual(compact["compact_terms_v"], 1)
        self.assertLess(len(json.dumps(compact, ensure_ascii=False)), len(json.dumps(orig, ensure_ascii=False)))
        rebuilt = expand_task_terms(compact)
        self.assertEqual(rebuilt["target_terms"], target_terms)

    def test_tok09_read_neighbor_context_readonly(self):
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            tdir = wd / "state" / "tasks"
            tdir.mkdir(parents=True)
            tfile = tdir / "dial_01.json"
            tfile.write_text(
                json.dumps({
                    "targets": {"1": "Line one", "2": "Line two", "3": "Line three", "4": "Line four"},
                    "target_meta": {"2": {"edid": "GuardA"}},
                }),
                encoding="utf-8",
            )
            res = read_neighbor_context(wd, "dial_01", "2", window=1)
            self.assertTrue(res["ok"])
            self.assertEqual([n["id"] for n in res["neighbors"]], ["1", "2", "3"])
            self.assertTrue(res["neighbors"][1]["is_target"])
            self.assertFalse(read_neighbor_context(wd, "../bad", "1")["ok"])
            self.assertFalse(read_neighbor_context(wd, "dial_01", "99")["ok"])


if __name__ == "__main__":
    unittest.main()
