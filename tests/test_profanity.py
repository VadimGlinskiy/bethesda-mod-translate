from __future__ import annotations

import hashlib
import html
import json
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from translator.mod_update import ModRecord, VersionDiff, carry_over_translations
from translator.profanity import contains_explicit_profanity
from translator.qa_checks import validate_record_translation
from translator import eet_tool_impl
from translator.agent_queue import _select_relevant_terms, build_base_rules
from translator.work_maintenance import verify_output


def _record(original: str, translated: str) -> ET.Element:
    element = ET.Element("ESP")
    for name, value in (
        ("GRUP", "INFO"),
        ("CHAMP", "NAM1"),
        ("ORIGINAL", original),
    ):
        ET.SubElement(element, name).text = value
    return element


class ExplicitProfanityTests(unittest.TestCase):
    def test_detects_explicit_families_and_inflections(self) -> None:
        for text in (
            "Блядь, что это?",
            "Они заебались ждать.",
            "Это пиздец.",
            "Сука, опять заперто.",
            "Эти суки всё испортили.",
            "Пидарас, опять заперто.",
            "Какой же гандон.",
            "Убери эту залупу.",
            "xуй",
            "п*здец",
            "бл*дь",
            "х*й",
            "пздц",
            "п и з д е ц",
            "е б а т ь",
            "х у й",
            "b.l.y.a.t",
            "p1zdets",
        ):
            with self.subTest(text=text):
                self.assertTrue(contains_explicit_profanity(text))

    def test_ignores_neutral_words_and_non_obscene_substitutions(self) -> None:
        for text in (
            "Останься себе на уме.",
            "Ребёнок колебался у двери.",
            "Не перебарщивай с выражениями.",
            "Хер с ним, химия и хипстерская музыка.",
            "Чёрт побери, мерзавец и сволочь.",
            "Это очень плохо.",
        ):
            with self.subTest(text=text):
                self.assertFalse(contains_explicit_profanity(text))

    def test_xml_validation_checks_only_the_translation(self) -> None:
        element = _record("What the fuck happened?", "Чёрт побери, что произошло?")
        errors, _warnings = validate_record_translation(
            element,
            "Чёрт побери, что произошло?",
            book_text_fields=set(),
            tag_check_all=False,
            check_cp1251=False,
            script_code_unchanged=lambda *_: True,
        )
        self.assertNotIn("explicit_profanity", errors)

        element = _record("A neutral line.", "Блядь, всё сломалось.")
        errors, _warnings = validate_record_translation(
            element,
            "Блядь, всё сломалось.",
            book_text_fields=set(),
            tag_check_all=False,
            check_cp1251=False,
            script_code_unchanged=lambda *_: True,
        )
        self.assertIn("explicit_profanity", errors)

    def test_each_dispatched_task_contains_the_translation_policy(self) -> None:
        self.assertIn("Не используй русскую обсценную лексику", build_base_rules(eet_tool_impl))

    def test_version_carryover_requeues_a_translation_that_fails_the_policy(self) -> None:
        old = ModRecord(
            idx=1, grup="MISC", form_id="00000001", edid="Item", champ="FULL",
            index="0", original="Item", translation="Блядь, вещь.",
        )
        new = ModRecord(
            idx=9, grup="MISC", form_id="00000001", edid="Item", champ="FULL",
            index="0", original="Item",
        )
        result = carry_over_translations(VersionDiff(unchanged=[(old, new)]))
        self.assertNotIn(new.idx, result.applied)
        self.assertEqual(result.remaining_queue_indices, [new.idx])
        self.assertEqual(result.rejected_validation[0]["reason"], "explicit_profanity")

    def test_agent_submission_returns_repairable_validation_feedback(self) -> None:
        root = Path(__file__).resolve().parents[1]
        cli = root / "bethesda_translate.py"
        with tempfile.TemporaryDirectory(prefix="bmt-profanity-submit-") as temporary:
            temp = Path(temporary)
            source = temp / "mod.xml"
            work = temp / "work"
            source.write_text(
                '<?xml version="1.0" encoding="utf-8"?>'
                "<DocumentElement><ESP><EDID>PolicyTestUnique</EDID><ID>00000001</ID>"
                "<GRUP>MISC</GRUP><CHAMP>FULL</CHAMP><ORIGINAL>Unique policy test item.</ORIGINAL>"
                "<TRADUIT></TRADUIT><STATUS>0</STATUS><INDEX>0</INDEX></ESP></DocumentElement>",
                encoding="utf-8",
            )

            def run(*args: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [sys.executable, str(cli), "--game", "fallout4", *args],
                    cwd=root,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=False,
                )

            started = run("start", str(source), "--work", str(work))
            self.assertEqual(started.returncode, 0, started.stdout + started.stderr)
            dispatched = run("next-task", "--work", str(work))
            self.assertEqual(dispatched.returncode, 0, dispatched.stdout + dispatched.stderr)
            dispatch = json.loads(dispatched.stdout)
            task = json.loads(Path(dispatch["task_file"]).read_text(encoding="utf-8"))
            target_key = next(iter(task["targets"]))
            response = {
                "task_id": task["task_id"],
                "dispatch_id": task["dispatch_id"],
                "project_id": task["project_id"],
                "translations": {target_key: "Блядь, вещь."},
            }
            response_path = temp / "answer.json"
            response_path.write_text(json.dumps(response, ensure_ascii=False), encoding="utf-8")
            submitted = run(
                "submit-task", "--work", str(work), "--task-id", task["task_id"],
                "--response", str(response_path),
            )
            self.assertEqual(submitted.returncode, 0, submitted.stdout + submitted.stderr)
            result = json.loads(submitted.stdout)
            self.assertEqual(result["rejected"], 1)
            self.assertIn("explicit_profanity", next(iter(result["rejected_keys"].values())))
            self.assertIn(target_key, result["repair_feedback"])
            self.assertIn("сохранив", result["repair_feedback"][target_key])

    def test_plugin_backed_queue_submission_rejects_profanity(self) -> None:
        root = Path(__file__).resolve().parents[1]
        cli = root / "bethesda_translate.py"
        with tempfile.TemporaryDirectory(prefix="bmt-plugin-profanity-submit-") as temporary:
            temp = Path(temporary)
            source = temp / "projection.xml"
            work = temp / "work"
            source.write_text(
                '<?xml version="1.0" encoding="utf-8"?>'
                "<DocumentElement><ESP><EDID>PluginPolicyTest</EDID><ID>00000001</ID>"
                "<GRUP>MISC</GRUP><CHAMP>FULL</CHAMP><ORIGINAL>Unique policy test item.</ORIGINAL>"
                "<TRADUIT></TRADUIT><STATUS>0</STATUS><INDEX>0</INDEX></ESP></DocumentElement>",
                encoding="utf-8",
            )
            run = lambda *args: subprocess.run(
                [sys.executable, str(cli), "--game", "fallout4", *args],
                cwd=root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            started = run("start", str(source), "--work", str(work))
            self.assertEqual(started.returncode, 0, started.stdout + started.stderr)

            plugin = temp / "source.esp"
            plugin.write_bytes(b"synthetic plugin input")
            projection_package = work / "state" / "plugin" / "projection.json"
            projection_package.parent.mkdir(parents=True, exist_ok=True)
            projection_package.write_text("{}\n", encoding="utf-8")
            digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
            metadata = {
                "schema_version": 1,
                "source_plugin_path": str(plugin),
                "source_sha256": digest(plugin),
                "projection_package_path": str(projection_package),
                "projection_package_sha256": digest(projection_package),
                "source_xml_path": str(source),
                "source_xml_sha256": digest(source),
            }
            (projection_package.parent / "project.json").write_text(
                json.dumps(metadata), encoding="utf-8"
            )

            dispatched = run("next-task", "--work", str(work))
            self.assertEqual(dispatched.returncode, 0, dispatched.stdout + dispatched.stderr)
            dispatch = json.loads(dispatched.stdout)
            task = json.loads(Path(dispatch["task_file"]).read_text(encoding="utf-8"))
            target_key = next(iter(task["targets"]))
            response_path = temp / "answer.json"
            response_path.write_text(
                json.dumps({
                    "task_id": task["task_id"],
                    "dispatch_id": task["dispatch_id"],
                    "project_id": task["project_id"],
                    "translations": {target_key: "Пиздец, вещь."},
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            submitted = run(
                "submit-task", "--work", str(work), "--task-id", task["task_id"],
                "--response", str(response_path),
            )

            self.assertEqual(submitted.returncode, 0, submitted.stdout + submitted.stderr)
            result = json.loads(submitted.stdout)
            self.assertEqual(result["rejected"], 1)
            self.assertIn("explicit_profanity", next(iter(result["rejected_keys"].values())))

    def test_final_output_verification_rejects_profanity(self) -> None:
        with tempfile.TemporaryDirectory(prefix="bmt-profanity-finalize-") as temporary:
            root = Path(temporary)
            source = root / "source.xml"
            output = root / "output.xml"
            source.write_text(
                "<DocumentElement><ESP><EDID>PolicyTestUnique</EDID><ID>00000001</ID>"
                "<GRUP>MISC</GRUP><CHAMP>FULL</CHAMP><ORIGINAL>Item</ORIGINAL>"
                "<TRADUIT></TRADUIT><INDEX>0</INDEX></ESP></DocumentElement>",
                encoding="utf-8",
            )
            output.write_text(
                "<DocumentElement><ESP><EDID>PolicyTestUnique</EDID><ID>00000001</ID>"
                "<GRUP>MISC</GRUP><CHAMP>FULL</CHAMP><ORIGINAL>Item</ORIGINAL>"
                "<TRADUIT>Пиздец.</TRADUIT><INDEX>0</INDEX></ESP></DocumentElement>",
                encoding="utf-8",
            )

            result = verify_output(eet_tool_impl, root / "work", source, output)

            self.assertFalse(result["ok"])
            self.assertEqual(result["explicit_profanity_count"], 1)

    def test_glossary_evidence_is_kept_but_profane_translation_is_not_sent_as_a_hint(self) -> None:
        with tempfile.TemporaryDirectory(prefix="bmt-profanity-glossary-") as temporary:
            work = Path(temporary)
            (work / "glossary.json").write_text(
                json.dumps({
                    "item": {
                        "orig": "Rare item name",
                        "ru": "Пиздец",
                        "grup": "MISC",
                        "champ": "FULL",
                    }
                }, ensure_ascii=False),
                encoding="utf-8",
            )

            terms, target_terms = _select_relevant_terms(
                eet_tool_impl,
                work,
                "Rare item name",
                target_contexts=[{"key": "1", "text": "Rare item name", "grup": "MISC", "champ": "FULL"}],
                with_target_terms=True,
            )

            self.assertEqual(terms, {})
            self.assertEqual(target_terms, {})
            stored = json.loads((work / "glossary.json").read_text(encoding="utf-8"))
            self.assertEqual(stored["item"]["ru"], "Пиздец")


if __name__ == "__main__":
    unittest.main()
