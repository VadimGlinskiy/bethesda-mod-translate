"""Unit tests for FINAL-01, FINAL-02, and FINAL-04 quality diagnostic helpers."""
from __future__ import annotations

import unittest

from translator.quality_checks import (
    check_speaker_register_consistency,
    extract_confirmed_quest_links,
    scan_dialogue_scene_signals,
)


class FinalQualityTests(unittest.TestCase):
    def test_final01_register_consistency(self):
        lines = [
            {"id": "1", "speaker": "NPC_A", "addressee": "Player", "trad": "Ты принёс ключ?"},
            {"id": "2", "speaker": "NPC_A", "addressee": "Player", "trad": "Вы готовы идти?"},
            {"id": "3", "speaker": "NPC_B", "addressee": "Player", "trad": "Вы готовы?"},
            {"id": "4", "speaker": "", "addressee": "Player", "trad": "Ты тут?"},
        ]
        findings = check_speaker_register_consistency(lines)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["speaker"], "NPC_A")
        self.assertEqual(findings[0]["registers"], ["ty", "vy"])

    def test_final02_confirmed_quest_links_only(self):
        recs = [
            {"id": "1", "grup": "QUST", "champ": "CNAM", "quest": "MQ01", "stage": 10},
            {"id": "2", "grup": "INFO", "champ": "NAM1", "quest": "MQ01", "stage": 20},
            {"id": "3", "grup": "INFO", "champ": "NAM1", "quest": "", "stage": 30},
            {"id": "4", "grup": "MISC", "champ": "FULL", "quest": "MQ01", "stage": 0},
        ]
        links = extract_confirmed_quest_links(recs)
        self.assertEqual(list(links.keys()), ["MQ01"])
        self.assertEqual(len(links["MQ01"]), 2)
        self.assertTrue(all(x["confirmed"] for x in links["MQ01"]))

    def test_final04_dialogue_scene_repetition_signals(self):
        scenes = {
            "s1": [
                {"trad": "Проходите, не задерживайтесь здесь."},
                {"trad": "Проходите, не задерживайтесь здесь."},
                {"trad": "Проходите, не задерживайтесь здесь."},
                {"trad": "Эй!"},
                {"trad": "Эй!"},
                {"trad": "Эй!"},
            ]
        }
        sigs = scan_dialogue_scene_signals(scenes, repeat_threshold=3)
        self.assertEqual(len(sigs), 1)
        self.assertEqual(sigs[0]["code"], "repeated_phrase")
        self.assertEqual(len(sigs[0]["items"]), 1)


if __name__ == "__main__":
    unittest.main()
