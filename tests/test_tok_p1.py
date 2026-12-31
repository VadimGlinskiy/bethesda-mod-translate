"""Unit tests for TOK-12..TOK-20 pure helpers."""
from __future__ import annotations

import unittest

from translator.tok_p1_helpers import (
    build_resume_snapshot,
    build_retry_payload,
    compact_submit_ack,
    deduplicate_evidence_batch,
    find_unambiguous_entity_reuses,
    group_review_summary,
    rank_search_candidates,
    summarize_token_stats,
    validate_template_match,
)


class TokP1Tests(unittest.TestCase):
    def test_tok12_ranking_order(self):
        cands = [
            {"match_tier": "substring", "orig": "Guardhouse", "grup": "CELL", "champ": "FULL", "trad": "Караульня"},
            {"match_tier": "exact", "orig": "Guard", "grup": "NPC_", "champ": "FULL", "trad": "Стражник"},
            {"match_tier": "manual_decision", "orig": "Guard", "grup": "NPC_", "champ": "FULL", "trad": "Охранник"},
            {"match_tier": "context_exact", "orig": "Guard", "grup": "FACT", "champ": "FULL", "trad": "Стража"},
        ]
        ranked = rank_search_candidates(cands)
        self.assertEqual([r["match_tier"] for r in ranked], ["manual_decision", "context_exact", "exact", "substring"])

    def test_tok13_resume_snapshot(self):
        snap = build_resume_snapshot({"stage": "in_progress", "remaining": 120, "open_tasks": 1, "review_count": 2}, game="fallout4", ruleset_id="rs_abc")
        self.assertEqual(snap["game"], "fallout4")
        self.assertEqual(snap["blocking_review"], 2)
        self.assertEqual(snap["ruleset_id"], "rs_abc")

    def test_tok14_unambiguous_entity_reuse(self):
        records = [
            {"id": "1", "grup": "MISC", "champ": "FULL", "orig": "Wooden Crate"},
            {"id": "2", "grup": "INFO", "champ": "NAM1", "orig": "You are right."},
            {"id": "3", "grup": "MISC", "champ": "FULL", "orig": "Crate 2"},
        ]
        approved = {
            ("MISC", "FULL", "wooden crate"): "Деревянный ящик",
            ("INFO", "NAM1", "you are right."): "Ты прав.",
            ("MISC", "FULL", "crate 2"): "Ящик",  # missing number -> must be skipped
        }
        res = find_unambiguous_entity_reuses(records, approved)
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["reusable"][0]["id"], "1")
        self.assertEqual(res["skipped_mismatch"], 1)

    def test_tok15_template_modifier_guard(self):
        ok = validate_template_match(".303 Receiver", ".303 Receiver", "Ствольная коробка .303")
        self.assertTrue(ok["ok"])
        bad = validate_template_match("Advanced .303 Receiver", ".303 Receiver", "Ствольная коробка .303")
        self.assertFalse(bad["ok"])
        self.assertIn("Advanced", bad["extra_tokens"])

    def test_tok16_compact_submit_ack(self):
        ack = compact_submit_ack({"task_id": "t1", "status": "closed", "accepted": 10, "extra_noise": "x" * 500, "next_task": {"task_id": "t2"}, "next_action": {}})
        self.assertNotIn("extra_noise", ack)
        self.assertNotIn("next_action", ack)
        self.assertEqual(ack["next_task"]["task_id"], "t2")

    def test_tok17_deduplicate_evidence_batch(self):
        items = [
            {"query": "q1", "evidence_id": "e1", "snippet": "Shared long snippet"},
            {"query": "q2", "evidence_id": "e1", "snippet": "Shared long snippet"},
        ]
        out = deduplicate_evidence_batch(items)
        self.assertEqual(len(out["evidence"]), 1)
        self.assertEqual(out["items"][0]["evidence_ref"], "e1")
        self.assertEqual(out["items"][1]["evidence_ref"], "e1")

    def test_tok18_group_review_summary(self):
        items = [
            {"orig": "Guard", "trad": "Стражник", "blocking": True},
            {"orig": "Key", "trad": "Ключ"},
            {"orig": "Key", "trad": "Ключ"},
            {"orig": "Key", "trad": "Отмычка"},
        ]
        res = group_review_summary(items)
        self.assertEqual(res["blocking_count"], 1)
        self.assertEqual(res["groups"][0]["variants"][0], {"trad": "Ключ", "count": 2})

    def test_tok19_retry_payload_only_rejected(self):
        targets = {str(i): f"Text {i}" for i in range(1, 51)}
        rej = [{"id": "7", "translation": "Bad 7", "code": "missing_marker", "reason": "[[T0]] missing"}, {"id": "42", "translation": "Bad 42", "code": "forbidden_glyph"}]
        out = build_retry_payload(targets, rej)
        self.assertEqual(out["retry_count"], 2)
        self.assertEqual(out["accepted_untouched"], 48)
        self.assertEqual([x["id"] for x in out["items"]], ["7", "42"])

    def test_tok20_summarize_token_stats_no_double_count(self):
        events = [
            {"category": "entity", "request_bytes": 100, "response_bytes": 400, "accepted": 10, "replayed": False},
            {"category": "entity", "request_bytes": 100, "response_bytes": 400, "accepted": 10, "replayed": True},
            {"category": "dialogue", "request_bytes": 200, "response_bytes": 900, "accepted": 5, "replayed": False},
        ]
        stats = summarize_token_stats(events)
        self.assertEqual(stats["total_calls"], 3)
        self.assertEqual(stats["replayed_calls"], 1)
        self.assertEqual(stats["accepted_rows"], 15)
        self.assertEqual(stats["total_response_bytes"], 1700)


if __name__ == "__main__":
    unittest.main()
