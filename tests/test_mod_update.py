from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
import xml.etree.ElementTree as ET

from translator.eet_tool_impl import _carry_glossary_decisions
from translator.glossary_state import _empty_state, glossary_issue_id, save_glossary_state
from translator.mod_update import load_previous_work_snapshot


class ModUpdateSnapshotTests(unittest.TestCase):
    def test_snapshot_counts_xml_db_and_output_translations_with_correct_precedence(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mod_update_snapshot_") as temporary:
            root = Path(temporary)
            work = root / "work"
            (work / "state").mkdir(parents=True)
            (work / "out").mkdir()
            source = root / "mod.xml"
            xml = (
                "<DocumentElement>"
                "<ESP><GRUP>MISC</GRUP><ID>00000001</ID><EDID>One</EDID><CHAMP>FULL</CHAMP>"
                "<INDEX>1</INDEX><ORIGINAL>One</ORIGINAL><TRADUIT>Из XML</TRADUIT></ESP>"
                "<ESP><GRUP>MISC</GRUP><ID>00000002</ID><EDID>Two</EDID><CHAMP>FULL</CHAMP>"
                "<INDEX>2</INDEX><ORIGINAL>Two</ORIGINAL><TRADUIT /></ESP>"
                "<ESP><GRUP>MISC</GRUP><ID>00000003</ID><EDID>Three</EDID><CHAMP>FULL</CHAMP>"
                "<INDEX>3</INDEX><ORIGINAL>Three</ORIGINAL><TRADUIT>Третья</TRADUIT></ESP>"
                "</DocumentElement>"
            ).encode("utf-8")
            source.write_bytes(xml)
            (work / "orig_backup.xml").write_bytes(xml)
            digest = hashlib.sha256(xml).hexdigest()
            (work / "manifest.json").write_text(
                json.dumps({"mod_xml": str(source), "source_xml_sha256": digest}), encoding="utf-8"
            )
            database = sqlite3.connect(work / "state" / "project.sqlite")
            database.execute("CREATE TABLE records (idx INTEGER, status TEXT, translation TEXT)")
            database.execute("INSERT INTO records VALUES (0, 'validated', 'Из базы')")
            database.commit()
            database.close()
            (work / "out" / "chunk.json").write_text(
                json.dumps({"1": "Из output"}, ensure_ascii=False), encoding="utf-8"
            )

            _manifest, records, metadata = load_previous_work_snapshot(work)

            self.assertEqual([row.translation for row in records], ["Из базы", "Из output", "Третья"])
            self.assertEqual(metadata["previous_translated_count"], 3)
            self.assertEqual(
                set(metadata["translation_sources"]),
                {"state/project.sqlite", "out/chunk.json", "orig_backup.xml"},
            )

    def test_update_carries_glossary_decisions_into_new_revision(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mod_update_glossary_") as temporary:
            root = Path(temporary)
            old_work = root / "old"
            new_work = root / "new"
            new_work.mkdir()
            decision_id = glossary_issue_id("Iron Shield", grup="MISC", champ="FULL")
            old_state = _empty_state()
            old_state["decisions"][decision_id] = {
                "issue_id": decision_id,
                "term": "Iron Shield",
                "term_key": "iron shield",
                "context": {"grup": "MISC", "champ": "FULL", "sex": "", "scope": ""},
                "action": "approve",
                "translation": "Железный щит",
                "author": "test",
                "reason": "approved term",
                "updated_at": "test",
                "history": [],
                "record_identities": [],
            }
            save_glossary_state(old_work, old_state)
            xml = (
                "<DocumentElement><ESP><GRUP>MISC</GRUP><ID>00000001</ID><EDID>Common</EDID>"
                "<CHAMP>FULL</CHAMP><INDEX>0</INDEX><ORIGINAL>Iron Shield</ORIGINAL><TRADUIT /></ESP></DocumentElement>"
            )
            (new_work / "orig_backup.xml").write_text(xml, encoding="utf-8")
            result = _carry_glossary_decisions(old_work, new_work, ET.fromstring(xml).findall("ESP"))
            self.assertEqual(len(result["carried"]), 1)
            persisted = json.loads((new_work / "state" / "glossary_decisions.json").read_text(encoding="utf-8"))
            carried = next(iter(persisted["decisions"].values()))
            self.assertEqual(carried["translation"], "Железный щит")
            self.assertEqual(persisted["orphaned_decisions"], {})


if __name__ == "__main__":
    unittest.main()
