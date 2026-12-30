"""Regression tests for space_before_punctuation preserving original terminal banners."""
from __future__ import annotations

import unittest
import xml.etree.ElementTree as ET

from translator.qa_checks import validate_record_translation


def _make_elem(grup: str, champ: str, original: str) -> ET.Element:
    el = ET.Element("ESP")
    ET.SubElement(el, "GRUP").text = grup
    ET.SubElement(el, "CHAMP").text = champ
    ET.SubElement(el, "ORIGINAL").text = original
    return el


class TestSpaceBeforePunctBanner(unittest.TestCase):
    def test_terminal_banner_from_original_is_allowed(self) -> None:
        el = _make_elem("TERM", "BTXT", "   ! ! ERROR ! !\nNo valid robotics interface connected")
        errs, _ = validate_record_translation(
            el,
            "   ! ! ОШИБКА ! !\nИнтерфейс роботехники не подключен",
            book_text_fields=set(),
            tag_check_all=False,
            check_cp1251=False,
            script_code_unchanged=lambda *_: True,
        )
        self.assertNotIn("space_before_punctuation", errs)

    def test_new_space_before_punct_is_still_rejected(self) -> None:
        el = _make_elem("INFO", "NAM1", "Hello there!")
        errs, _ = validate_record_translation(
            el,
            "Привет !",
            book_text_fields=set(),
            tag_check_all=False,
            check_cp1251=False,
            script_code_unchanged=lambda *_: True,
        )
        self.assertIn("space_before_punctuation", errs)


if __name__ == "__main__":
    unittest.main()
