"""Unit tests for TOK-21..TOK-24."""
from __future__ import annotations

import unittest

from translator.game_profiles import load_profiles_json
from translator.tok_helpers import compute_ruleset_id
from translator.tok_p2_helpers import (
    MODEL_BUDGET_PROFILES,
    adapt_batch_size,
    check_tok_regressions,
    resolve_budget_profile,
)


class TokP2Tests(unittest.TestCase):
    def test_tok21_budget_profiles_and_fallback(self):
        for name in ("auto", "compact", "balanced", "quality", "local-small", "debug"):
            resolved, cfg = resolve_budget_profile(name)
            self.assertEqual(resolved, name)
            self.assertEqual(cfg, MODEL_BUDGET_PROFILES[name])
        fb_name, _ = resolve_budget_profile("unknown-model-xyz")
        self.assertEqual(fb_name, "balanced")
        self.assertLess(MODEL_BUDGET_PROFILES["local-small"]["max_targets"], MODEL_BUDGET_PROFILES["balanced"]["max_targets"])

    def test_tok22_adaptive_batch_sizing(self):
        self.assertEqual(adapt_batch_size(20, overflow=True), 10)
        self.assertEqual(adapt_batch_size(20, error_count=2), 15)
        self.assertEqual(adapt_batch_size(20, clean_streak=1), 20)
        self.assertEqual(adapt_batch_size(20, clean_streak=3), 24)
        self.assertEqual(adapt_batch_size(6, overflow=True, min_size=5), 5)
        self.assertEqual(adapt_batch_size(58, clean_streak=5, max_size=60), 60)

    def test_tok23_six_game_ruleset_uniqueness(self):
        games = sorted(load_profiles_json()["games"].keys())
        self.assertEqual(len(games), 6)
        ids = {compute_ruleset_id(g, "dialogue", "base") for g in games}
        self.assertEqual(len(ids), 6)

    def test_tok24_regression_guard_catches_bloat_and_quality_loss(self):
        base = {"tools_list_bytes": 5321, "total_response_bytes": 16903}
        self.assertTrue(check_tok_regressions(base, dict(base))["ok"])

        bad_size = check_tok_regressions(base, {"tools_list_bytes": 7000, "total_response_bytes": 16903})
        self.assertFalse(bad_size["ok"])
        self.assertEqual(bad_size["issues"][0]["code"], "tools_list_bytes_regression")

        bad_qual = check_tok_regressions(base, {**base, "dropped_targets": 1, "marker_errors": 2})
        self.assertFalse(bad_qual["ok"])
        codes = {i["code"] for i in bad_qual["issues"]}
        self.assertIn("dropped_targets", codes)
        self.assertIn("marker_errors", codes)


if __name__ == "__main__":
    unittest.main()
