"""Regression tests for oversized run-on sentences in translator.book_split."""
from __future__ import annotations

import unittest

from translator.book_split import split_book_prose


class TestBookSplitLongSentence(unittest.TestCase):
    def test_splits_oversized_legal_sentence_on_clauses_and_commas(self) -> None:
        clause = "Whereas the Governor and Company of Merchants, " + ", ".join(
            f"Citizen Number {i} of London" for i in range(40)
        )
        raw = "[[T0]] " + "; ".join([clause] * 5) + ". [[T1]]"
        markers = [
            {"token": "[[T0]]", "original": "<font face='$BRODY'>"},
            {"token": "[[T1]]", "original": "</font>"},
        ]
        parts = split_book_prose(raw, markers, max_chars=1500)
        self.assertIsNotNone(parts)
        assert parts is not None
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p["masked"]) <= 1500 for p in parts))
        self.assertEqual("".join(p["masked"] + p["sep"] for p in parts), raw)

    def test_returns_none_for_unbreakable_blob(self) -> None:
        blob = "A" * 5000
        self.assertIsNone(split_book_prose(blob, [], max_chars=1500))

    def test_short_prose_stays_single_part(self) -> None:
        raw = "Hello world. This is a short note."
        parts = split_book_prose(raw, [], max_chars=1500)
        self.assertIsNotNone(parts)
        assert parts is not None
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0]["masked"], raw)


if __name__ == "__main__":
    unittest.main()
