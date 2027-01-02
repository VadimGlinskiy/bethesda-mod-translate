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


if __name__ == "__main__":
    unittest.main()
