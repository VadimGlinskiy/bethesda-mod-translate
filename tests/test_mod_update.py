from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock
import xml.etree.ElementTree as ET

from translator import eet_tool_impl
from translator.eet_tool_impl import _carry_glossary_decisions
from translator.game_profiles import scoped_game_profile
from translator.glossary_state import _empty_state, glossary_issue_id, save_glossary_state
from translator.mod_update import load_previous_work_snapshot
from translator.work_revision import discover_latest_work_revision


def _write_mini_bdd(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE bdd (grup TEXT, champ TEXT, edid TEXT, orig TEXT, orig_norm TEXT, orig_lower TEXT, trad TEXT)"
    )
    conn.execute(
        "INSERT INTO bdd VALUES ('MISC', 'FULL', 'TestIronKey', 'Iron Key', 'iron key', 'iron key', 'Железный ключ')"
    )
    conn.commit()
    conn.close()


def _dir_hashes(directory: Path) -> dict[str, str]:
    return {
        p.relative_to(directory).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(directory.rglob("*"))
        if p.is_file()
    }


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

    def test_xml_update_resumes_after_interruption_at_save_boundaries(self) -> None:
        v1_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            "<DocumentElement>"
            "<ESP><GRUP>MISC</GRUP><ID>00000001</ID><EDID>OldUnchanged</EDID><CHAMP>FULL</CHAMP>"
            "<INDEX>0</INDEX><ORIGINAL>Iron Key</ORIGINAL><TRADUIT>Старый ключ</TRADUIT></ESP>"
            "<ESP><GRUP>MISC</GRUP><ID>00000002</ID><EDID>ChangedLine</EDID><CHAMP>FULL</CHAMP>"
            "<INDEX>0</INDEX><ORIGINAL>Old text</ORIGINAL><TRADUIT>Старый текст</TRADUIT></ESP>"
            "</DocumentElement>"
        )
        v2_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            "<DocumentElement>"
            "<ESP><GRUP>MISC</GRUP><ID>00000001</ID><EDID>OldUnchanged</EDID><CHAMP>FULL</CHAMP>"
            "<INDEX>0</INDEX><ORIGINAL>Iron Key</ORIGINAL><TRADUIT /></ESP>"
            "<ESP><GRUP>MISC</GRUP><ID>00000002</ID><EDID>ChangedLine</EDID><CHAMP>FULL</CHAMP>"
            "<INDEX>0</INDEX><ORIGINAL>New text</ORIGINAL><TRADUIT /></ESP>"
            "<ESP><GRUP>MISC</GRUP><ID>00000003</ID><EDID>AddedLine</EDID><CHAMP>FULL</CHAMP>"
            "<INDEX>0</INDEX><ORIGINAL>Fresh item</ORIGINAL><TRADUIT /></ESP>"
            "</DocumentElement>"
        )
        v2_other_xml = v2_xml.replace("Fresh item", "Different item")

        def make_update_args(new_xml: Path, prev: Path, target: Path, bdd: Path) -> argparse.Namespace:
            return argparse.Namespace(
                mod_xml=str(new_xml),
                previous_work=str(prev),
                work=str(target),
                db=str(bdd),
                tm=None,
                chunk_words=8000,
                only=None,
            )

        for boundary in ("before_prepare", "after_manifest", "after_update_auto"):
            with self.subTest(boundary=boundary), tempfile.TemporaryDirectory(prefix=f"xml_upd_{boundary}_") as td:
                root = Path(td)
                bdd = root / "bdd.sqlite"
                _write_mini_bdd(bdd)
                xml_v1 = root / "MyMod_v1.xml"
                xml_v2 = root / "MyMod_v2.xml"
                xml_other = root / "MyMod_other.xml"
                xml_v1.write_text(v1_xml, encoding="utf-8")
                xml_v2.write_text(v2_xml, encoding="utf-8")
                xml_other.write_text(v2_other_xml, encoding="utf-8")

                work_root = root / "work"
                prev_work = work_root / "MyMod"
                target_work = work_root / "MyMod_v2"

                with scoped_game_profile("oblivion", bdd_override=str(bdd)):
                    with contextlib.redirect_stdout(io.StringIO()):
                        eet_tool_impl.cmd_prepare(
                            argparse.Namespace(
                                mod_xml=str(xml_v1),
                                work=str(prev_work),
                                db=str(bdd),
                                tm=None,
                                chunk_words=8000,
                                only=None,
                                force=False,
                            )
                        )
                    prev_before = _dir_hashes(prev_work)

                    orig_prepare = eet_tool_impl.cmd_prepare
                    orig_write_atomic = eet_tool_impl._write_json_atomic

                    def fault_before_prepare(*_a, **_kw):
                        raise RuntimeError("crash before prepare")

                    def fault_after_manifest(prep_args):
                        orig_prepare(prep_args)
                        raise RuntimeError("crash after manifest")

                    def fault_after_auto(path, payload, *a, **kw):
                        orig_write_atomic(path, payload, *a, **kw)
                        if Path(path).name == "_update_auto.json":
                            raise RuntimeError("crash after update auto")

                    if boundary == "before_prepare":
                        patch_ctx = mock.patch.object(eet_tool_impl, "cmd_prepare", side_effect=fault_before_prepare)
                    elif boundary == "after_manifest":
                        patch_ctx = mock.patch.object(eet_tool_impl, "cmd_prepare", side_effect=fault_after_manifest)
                    else:
                        patch_ctx = mock.patch.object(eet_tool_impl, "_write_json_atomic", side_effect=fault_after_auto)

                    with patch_ctx, self.assertRaises(RuntimeError):
                        with contextlib.redirect_stdout(io.StringIO()):
                            eet_tool_impl.cmd_update(make_update_args(xml_v2, prev_work, target_work, bdd))

                    # Marker must be pending and discoverable as resume_update.
                    req = json.loads((target_work / "state" / "update_request.json").read_text(encoding="utf-8"))
                    self.assertEqual(req["status"], "pending")
                    disc = discover_latest_work_revision(
                        work_root,
                        game="oblivion",
                        source_path=xml_v2,
                        source_kind="xml",
                    )
                    self.assertEqual(disc["status"], "resume_update")
                    self.assertEqual(Path(disc["target_work_dir"]).resolve(), target_work.resolve())

                    # Mismatched source against pending revision must be rejected.
                    with self.assertRaises(SystemExit) as bad_ctx, contextlib.redirect_stderr(io.StringIO()):
                        eet_tool_impl.cmd_update(make_update_args(xml_other, prev_work, target_work, bdd))
                    self.assertEqual(bad_ctx.exception.code, 6)

                    # Clean retry finishes the revision in place.
                    out_buf = io.StringIO()
                    with contextlib.redirect_stdout(out_buf):
                        eet_tool_impl.cmd_update(make_update_args(xml_v2, prev_work, target_work, bdd))
                    report = json.loads(out_buf.getvalue())
                    self.assertEqual(Path(report["target_work"]).resolve(), target_work.resolve())

                    req_done = json.loads((target_work / "state" / "update_request.json").read_text(encoding="utf-8"))
                    self.assertEqual(req_done["status"], "complete")
                    carried = json.loads((target_work / "out" / "_update_auto.json").read_text(encoding="utf-8"))
                    self.assertEqual(carried, {"0": "Старый ключ"})

                    # Previous work directory remains byte-identical.
                    self.assertEqual(_dir_hashes(prev_work), prev_before)

                    # Completed revision now resolves as resume_project.
                    disc_done = discover_latest_work_revision(
                        work_root,
                        game="oblivion",
                        source_path=xml_v2,
                        source_kind="xml",
                    )
                    self.assertEqual(disc_done["status"], "resume_project")
                    self.assertEqual(Path(disc_done["resume_work_dir"]).resolve(), target_work.resolve())


if __name__ == "__main__":
    unittest.main()
