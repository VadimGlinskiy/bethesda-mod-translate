"""Tests for the 5 engine/MCP token-saving offloads."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from translator.eet_tool_impl import _is_non_translatable_noise
from translator.mcp_server import TOOLS
from translator.transport import normalize_prose_outside_markers
from translator.worker import WorkerServer


class TestTokenOffloads(unittest.TestCase):
    def test_1_scda_prose_auto_normalized_while_sctx_untouched(self) -> None:
        out, changed = normalize_prose_outside_markers("Отчёт — тест !", [], grup="SCPT", champ="SCDA", forbidden_glyphs=set("ёЁ—"))
        self.assertTrue(changed)
        self.assertEqual(out, "Отчет - тест!")

        sctx_in = 'MessageBox "Отчёт — тест !"'
        out2, changed2 = normalize_prose_outside_markers(sctx_in, [], grup="SCPT", champ="SCTX", forbidden_glyphs=set("ёЁ—"))
        self.assertFalse(changed2)
        self.assertEqual(out2, sctx_in)

    def test_2_non_translatable_noise_auto_pass(self) -> None:
        self.assertTrue(_is_non_translatable_noise("...................................."))
        self.assertTrue(_is_non_translatable_noise("12345 - 67890"))
        self.assertTrue(_is_non_translatable_noise("<font face='$BRODY'>[[T0]]</font>"))
        self.assertTrue(_is_non_translatable_noise("\ufffd\ufffd\ufffdzj&k'_"))
        self.assertFalse(_is_non_translatable_noise("Error"))
        self.assertFalse(_is_non_translatable_noise("OK"))
        self.assertFalse(_is_non_translatable_noise("Password123"))

    def test_3_worker_compacts_target_terms_and_deduplicates_ruleset(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tf = Path(td) / "t.json"
            payload = {
                "task_id": "t1",
                "kind": "book",
                "rules": "EN->RU very long rule text...",
                "terms": {},
                "target_terms": {
                    "1": {"Error": "Ошибка"},
                    "2": {"Error": "Ошибка"},
                },
                "targets": {"1": "Error", "2": "Error"},
            }
            tf.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            ws = WorkerServer()
            res1 = ws._attach_inline_task_payload({"data": {"task_file": str(tf)}})
            tp1 = res1["data"]["task_payload"]
            self.assertEqual(tp1["compact_terms_v"], 1)
            self.assertNotIn("target_terms", tp1)
            self.assertEqual(tp1["target_term_refs"], {"1": ["Error"], "2": ["Error"]})
            rid = tp1["ruleset_id"]
            self.assertTrue(rid.startswith("rs_"))
            self.assertEqual(tp1["rules"], "EN->RU very long rule text...")

            # Second task with identical ruleset omits verbose rules text
            res2 = ws._attach_inline_task_payload({"data": {"task_file": str(tf)}})
            tp2 = res2["data"]["task_payload"]
            self.assertEqual(tp2["ruleset_id"], rid)
            self.assertEqual(tp2["rules"], f"Same rules as {rid}.")

    def test_5_extend_scope_tool_registered(self) -> None:
        names = [t["name"] for t in TOOLS]
        self.assertIn("bmt_project_extend_scope", names)

    def test_6_term_and_entity_dedup_in_plan(self) -> None:
        import xml.etree.ElementTree as ET
        from translator.eet_tool_impl import build_translation_plan

        def _esp(grup: str, champ: str, edid: str, orig: str):
            el = ET.Element("ESP")
            for tag, val in (("GRUP", grup), ("CHAMP", champ), ("EDID", edid), ("ORIGINAL", orig), ("TRADUIT", ""), ("STATUS", "0")):
                c = ET.SubElement(el, tag)
                c.text = val
            return el

        esps = [
            _esp("TERM", "UNAM", "TermA", "Personality parameter reset."),
            _esp("TERM", "UNAM", "TermB", "Personality parameter reset."),
            _esp("MISC", "FULL", "Item1", "Rusty Wrench"),
            _esp("MISC", "FULL", "Item2", "Rusty Wrench"),
        ]
        plan = build_translation_plan(esps, {}, {}, {})
        self.assertEqual(plan["category_by_idx"][0], "model")
        self.assertEqual(plan["category_by_idx"][1], "duplicate")
        self.assertEqual(plan["duplicate_map"][1], 0)
        self.assertEqual(plan["category_by_idx"][2], "model")
        self.assertEqual(plan["category_by_idx"][3], "duplicate")
        self.assertEqual(plan["duplicate_map"][3], 2)

    def test_7_propagate_numeric_and_date_templates(self) -> None:
        from translator.exact_reuse import propagate_numeric_templates

        known = {
            "Cloud Cover Level 2": "Облачность, уровень 2",
            "Internal Company Email - Date: 14/09/2077": "Внутренняя почта — дата: 14.09.2077",
        }
        pending = {
            "k1": "Cloud Cover Level 11",
            "k2": "Internal Company Email - Date: 22/10/2077",
            "k3": "Unrelated line",
        }
        got = propagate_numeric_templates(known, pending)
        self.assertEqual(got, {
            "k1": "Облачность, уровень 11",
            "k2": "Внутренняя почта — дата: 22.10.2077",
        })

    def test_8_exact_reuse_term_cross_champ_fallback(self) -> None:
        import sqlite3
        import xml.etree.ElementTree as ET
        from translator.exact_reuse import find_exact_repeat_candidates

        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE glossary_live (term_key TEXT, context_key TEXT, translation TEXT, status TEXT)")
        con.execute("INSERT INTO glossary_live VALUES ('opening message', 'TERM:RNAM', 'Приветственное сообщение', 'approved')")
        el = ET.Element("ESP")
        for tag, val in (("GRUP", "TERM"), ("CHAMP", "ITXT"), ("ORIGINAL", "Opening Message")):
            c = ET.SubElement(el, tag)
            c.text = val
        matches = find_exact_repeat_candidates(con, [el], [0])
        con.close()
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["translation"], "Приветственное сообщение")

    def test_9_short_translations_and_finalize_verify_schema(self) -> None:
        by_name = {t["name"]: t["inputSchema"]["properties"] for t in TOOLS}
        self.assertIn("translations", by_name["bmt_task_submit"])
        self.assertIn("verify", by_name["bmt_finalize"])


if __name__ == "__main__":
    unittest.main()
