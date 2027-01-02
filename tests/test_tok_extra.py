"""Unit tests for additional token helpers."""
from __future__ import annotations

import unittest

from translator.mcp_server import TOOLS
from translator.tok_extra_helpers import (
    NegativeLookupCache,
    build_stable_prompt_prefix,
    detect_noop_loop,
    estimate_task_complexity,
    expand_short_submit_keys,
    map_short_submit_keys,
    measure_mcp_tools_overhead,
)


class TokExtraTests(unittest.TestCase):
    def test_tok25_stable_prefix_deterministic(self):
        p1 = build_stable_prompt_prefix("skyrim", "dialogue", "No yo")
        p2 = build_stable_prompt_prefix("skyrim", "dialogue", "No yo")
        p3 = build_stable_prompt_prefix("oblivion", "dialogue", "No yo")
        self.assertEqual(p1, p2)
        self.assertNotEqual(p1["ruleset_id"], p3["ruleset_id"])

    def test_tok26_short_submit_keys_strict_round_trip(self):
        targets = {"rec_100": "Hello", "rec_200": "World"}
        smap = map_short_submit_keys(targets)
        ok = expand_short_submit_keys(smap, {"1": "Привет", "2": "Мир"})
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["translations"], {"rec_100": "Привет", "rec_200": "Мир"})

        ok_int = expand_short_submit_keys(smap, {1: "Привет", "2": "Мир"})  # type: ignore[dict-item]
        self.assertTrue(ok_int["ok"])
        self.assertEqual(ok_int["translations"], {"rec_100": "Привет", "rec_200": "Мир"})

        bad = expand_short_submit_keys(smap, {"1": "Привет", "3": "Лишний"})
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error"]["missing"], ["2"])
        self.assertEqual(bad["error"]["extra"], ["3"])

    def test_tok27_measure_live_mcp_tools_overhead(self):
        report = measure_mcp_tools_overhead(TOOLS)
        self.assertEqual(report["tool_count"], 21)
        self.assertGreater(report["total_bytes"], 3000)
        self.assertEqual(len(report["top_5"]), 5)

    def test_tok28_negative_cache_only_confirmed_empty(self):
        cache = NegativeLookupCache(max_entries=2)
        self.assertFalse(cache.record("skyrim", "bdd", "exact", "err", {"status": "error", "total": 0}))
        self.assertFalse(cache.record("skyrim", "bdd", "exact", "miss", {"status": "missing", "total": 0}))
        self.assertFalse(cache.record("skyrim", "bdd", "full", "cap", {"status": "ready", "total": 0, "scan_capped": True}))
        self.assertTrue(cache.record("skyrim", "bdd", "exact", "nope", {"status": "ready", "total": 0}))
        self.assertTrue(cache.has_confirmed_miss("skyrim", "bdd", "exact", "nope"))
        cache.bump_version()
        self.assertFalse(cache.has_confirmed_miss("skyrim", "bdd", "exact", "nope"))

    def test_tok29_complexity_estimation(self):
        simple = estimate_task_complexity({"1": "Iron Key", "2": "Silver Ring"})
        self.assertEqual(simple["recommended_batch"], "normal")
        complex_t = estimate_task_complexity(
            {"1": "MessageBox \"Hi %PCName\" [[T0]]"},
            {"1": {"grup": "SCPT"}},
        )
        self.assertEqual(complex_t["format_risk"], "high")
        self.assertEqual(complex_t["recommended_batch"], "small")

    def test_tok30_noop_loop_detector(self):
        calls = [{"tool": "bmt_progress", "err": "x"}] * 3
        self.assertTrue(detect_noop_loop(calls)["loop_detected"])
        calls2 = [{"tool": "a"}, {"tool": "b"}, {"tool": "c"}]
        self.assertFalse(detect_noop_loop(calls2)["loop_detected"])


if __name__ == "__main__":
    unittest.main()
