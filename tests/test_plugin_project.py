from __future__ import annotations

import json
import hashlib
import io
import tempfile
import shutil
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from translator.plugin_project import (
    PluginProjectError,
    _translated_projection_package,
    _resolve_plugin_update_work_dir,
    _xml_projection_row_map,
    _verify_update_snapshot,
    core_game,
    resolve_core_binary,
    run_core_requests,
    assert_plugin_source_current,
    _write_json_atomic,
    compare_projection_packages,
    plugin_project_lock,
    sha256_file,
)
from translator import plugin_project
from translator.mcp_server import McpStdioServer


ROOT = Path(__file__).resolve().parents[1]


class _XmlTool:
    @staticmethod
    def _parse_eet_xml(path: Path) -> ET.Element:
        return ET.parse(path).getroot()

    @staticmethod
    def cmd_start(args) -> None:
        return None

    @staticmethod
    def _write_json_atomic(path: Path, value: dict) -> None:
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class PluginProjectTests(unittest.TestCase):
    def test_plugin_update_uses_stable_logical_directory_and_resumes_it(self) -> None:
        with tempfile.TemporaryDirectory(prefix="plugin_update_paths_") as temporary:
            root = Path(temporary)
            work = root / "Better Cities Resources_4F8CCA7A"
            work.mkdir()
            old_plugin = root / "old" / "Better Cities Resources.esm"
            new_plugin = root / "new" / "Better Cities Resources.esm"
            old_plugin.parent.mkdir()
            new_plugin.parent.mkdir()
            old_plugin.write_bytes(b"old")
            new_plugin.write_bytes(b"new")
            metadata = {
                "source_plugin_path": str(old_plugin),
                "source_sha256": "a" * 64,
            }
            target = _resolve_plugin_update_work_dir(work, metadata, new_plugin, "b" * 64, None)
            self.assertEqual(target.name, "Better Cities Resources")
            self.assertTrue(target.parent.samefile(root))
            (target / "state" / "plugin").mkdir(parents=True)
            (target / "state" / "plugin" / "project.json").write_text(
                json.dumps({
                    "schema_version": 1,
                    "update": {
                        "previous_work": str(work),
                        "previous_source_sha256": "a" * 64,
                        "new_source_sha256": "b" * 64,
                    },
                }),
                encoding="utf-8",
            )
            self.assertEqual(_resolve_plugin_update_work_dir(work, metadata, new_plugin, "b" * 64, None), target)

    def test_update_snapshot_rejects_manifest_binding_drift(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / "work"
            work.mkdir()
            source_xml = work / "source.xml"
            source_xml.write_text("<DocumentElement />\n", encoding="utf-8")
            package = work / "projection.json"
            package.write_text('{"rows":[]}\n', encoding="utf-8")
            metadata = {
                "source_xml_path": str(source_xml),
                "source_xml_sha256": sha256_file(source_xml),
                "projection_package_path": str(package),
                "projection_package_sha256": sha256_file(package),
                "source_sha256": "a" * 64,
                "game": "oblivion",
            }
            manifest_path = work / "manifest.json"
            binding = {
                "metadata_path": str(work / "state" / "plugin" / "project.json"),
                "source_sha256": metadata["source_sha256"],
                "projection_package_sha256": metadata["projection_package_sha256"],
                "game": metadata["game"],
            }
            manifest_path.write_text(
                json.dumps(
                    {
                        "mod_xml": str(source_xml),
                        "source_xml_sha256": metadata["source_xml_sha256"],
                        "plugin_project": binding,
                    }
                ),
                encoding="utf-8",
            )
            self.assertTrue(_verify_update_snapshot(work, metadata))

            for key, value in (("metadata_path", str(work / "other.json")), ("game", "skyrim")):
                with self.subTest(key=key):
                    tampered = dict(binding)
                    tampered[key] = value
                    manifest_path.write_text(
                        json.dumps(
                            {
                                "mod_xml": str(source_xml),
                                "source_xml_sha256": metadata["source_xml_sha256"],
                                "plugin_project": tampered,
                            }
                        ),
                        encoding="utf-8",
                    )
                    with self.assertRaises(PluginProjectError):
                        _verify_update_snapshot(work, metadata)

    def test_final_projection_uses_migration_map_and_skips_changed_source(self) -> None:
        with tempfile.TemporaryDirectory(prefix="plugin_projection_map_") as temporary:
            work = Path(temporary) / "work"
            source_xml = Path(temporary) / "source.xml"
            final_xml = Path(temporary) / "final.xml"
            source_xml.write_text(
                "<DocumentElement>"
                "<ESP><GRUP>MISC</GRUP><ID>00000002</ID><CHAMP>FULL</CHAMP><ORIGINAL>Changed</ORIGINAL><TRADUIT /></ESP>"
                "<ESP><GRUP>MISC</GRUP><ID>00000001</ID><CHAMP>FULL</CHAMP><ORIGINAL>Exact</ORIGINAL><TRADUIT /></ESP>"
                "</DocumentElement>",
                encoding="utf-8",
            )
            final_xml.write_text(
                "<DocumentElement>"
                "<ESP><GRUP>MISC</GRUP><ID>00000002</ID><CHAMP>FULL</CHAMP><ORIGINAL>Changed</ORIGINAL><TRADUIT>Не переносить</TRADUIT></ESP>"
                "<ESP><GRUP>MISC</GRUP><ID>00000001</ID><CHAMP>FULL</CHAMP><ORIGINAL>Exact</ORIGINAL><TRADUIT>Точное</TRADUIT></ESP>"
                "</DocumentElement>",
                encoding="utf-8",
            )
            projection = {
                "rows": [
                    {"entry_id": "a" * 64, "grup": "MISC", "id": "00000001", "champ": "FULL", "original": "Exact"},
                    {"entry_id": "b" * 64, "grup": "MISC", "id": "00000002", "champ": "FULL", "original": "Old"},
                ],
                "package": {"entries": [{"id": "a" * 64, "translation": None}, {"id": "b" * 64, "translation": None}]},
            }
            package_path = work / "state" / "plugin" / "projection.json"
            package_path.parent.mkdir(parents=True)
            package_path.write_text(json.dumps(projection), encoding="utf-8")
            row_map_path = package_path.parent / "row-map.json"
            payload = {
                "schema_version": 1,
                "source_xml_sha256": sha256_file(source_xml),
                "projection_package_sha256": sha256_file(package_path),
                "rows": [
                    {"projection_index": 0, "xml_index": 1, "match": "exact_source"},
                    {"projection_index": 1, "xml_index": 0, "match": "source_changed"},
                ],
            }
            row_map_path.write_text(json.dumps(payload), encoding="utf-8")
            metadata = {
                "source_xml_path": str(source_xml),
                "source_xml_sha256": sha256_file(source_xml),
                "projection_package_path": str(package_path),
                "projection_package_sha256": sha256_file(package_path),
                "xml_row_map_path": str(row_map_path),
                "xml_row_map_sha256": sha256_file(row_map_path),
                "xml_row_map_source_xml_sha256": sha256_file(source_xml),
                "xml_row_map_projection_sha256": sha256_file(package_path),
            }
            result_path, count = _translated_projection_package(_XmlTool(), work, metadata, final_xml)
            result = json.loads(result_path.read_text(encoding="utf-8"))
            self.assertEqual(count, 1)
            self.assertEqual(result["rows"][0]["traduit"], "Точное")
            self.assertEqual(result["rows"][1].get("traduit", ""), "")

    def test_xml_project_migration_preserves_existing_progress_and_glossary(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source_xml = root / "source.xml"
            source_plugin = root / "source.esp"
            binary = root / "bethesda-plugin-core.exe"
            work = root / "work"
            work.mkdir()
            state = work / "state"
            state.mkdir()
            (state / "project.sqlite").write_bytes(b"existing-project-state")
            glossary = work / "glossary.json"
            glossary.write_text('{"preserved":true}\n', encoding="utf-8")
            source_plugin.write_bytes(b"synthetic-plugin")
            binary.write_bytes(b"worker-placeholder")
            source_xml.write_text(
                "<DocumentElement>"
                "<ESP><GRUP>MISC</GRUP><ID>00000001</ID><EDID>One</EDID><CHAMP>FULL</CHAMP>"
                "<ORIGINAL>One</ORIGINAL><TRADUIT>Первый</TRADUIT><INDEX>1</INDEX><IDSTEXTE>-1</IDSTEXTE></ESP>"
                "<ESP><GRUP>MISC</GRUP><ID>00000002</ID><EDID>Two</EDID><CHAMP>FULL</CHAMP>"
                "<ORIGINAL>Two</ORIGINAL><TRADUIT /><INDEX>2</INDEX><IDSTEXTE>-1</IDSTEXTE></ESP>"
                "</DocumentElement>",
                encoding="utf-8",
            )
            source_hash = sha256_file(source_xml)
            shutil.copyfile(source_xml, work / "orig_backup.xml")
            manifest = {"mod_xml": str(source_xml), "source_xml_sha256": source_hash, "only_kinds": ["entity"]}
            (work / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            rows = [
                {"entry_id": "a" * 64, "id": "00000001", "grup": "MISC", "edid": "One", "champ": "FULL", "original": "One", "index": 1, "idstexte": -1},
                {"entry_id": "b" * 64, "id": "00000002", "grup": "MISC", "edid": "Two", "champ": "FULL", "original": "Two", "index": 2, "idstexte": -1},
            ]

            def fake_extract(_binary: Path, requests: list[dict]) -> list[dict]:
                arguments = requests[0]["arguments"]
                Path(arguments["package_path"]).write_text(
                    json.dumps({"rows": rows, "package": {"entries": [{"id": row["entry_id"]} for row in rows]}}),
                    encoding="utf-8",
                )
                Path(arguments["xml_path"]).write_text("<DocumentElement />", encoding="utf-8")
                return [{"extraction_complete": True}]

            with patch.object(plugin_project, "resolve_core_binary", return_value=binary), patch.object(
                plugin_project, "run_core_requests", side_effect=fake_extract
            ):
                result = plugin_project.migrate_xml_project_to_plugin(
                    _XmlTool(),
                    game="oblivion",
                    plugin_path=source_plugin,
                    work_dir=work,
                    encoding="windows1252",
                    core_binary=binary,
                )

            self.assertEqual(result["action"], "migrated_xml_project")
            self.assertEqual(result["matched_rows"], 2)
            self.assertEqual(result["existing_translation_rows"], 1)
            self.assertEqual((state / "project.sqlite").read_bytes(), b"existing-project-state")
            self.assertEqual(glossary.read_text(encoding="utf-8"), '{"preserved":true}\n')
            self.assertEqual(sha256_file(source_xml), source_hash)
            updated_manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(updated_manifest["source_xml_sha256"], source_hash)
            self.assertEqual(updated_manifest["source_mode"], "plugin")
            metadata = json.loads((work / "state" / "plugin" / "project.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["migration"]["row_match"], "unique_source_then_record_field")
            self.assertTrue(assert_plugin_source_current(work))

    def test_xml_projection_row_map_handles_reorder_and_changed_source_without_carrying_it(self) -> None:
        xml_root = ET.fromstring(
            "<DocumentElement>"
            "<ESP><GRUP>MISC</GRUP><ID>00000001</ID><CHAMP>FULL</CHAMP><ORIGINAL>Changed text</ORIGINAL><INDEX>7</INDEX></ESP>"
            "<ESP><GRUP>MISC</GRUP><ID>00000002</ID><CHAMP>FULL</CHAMP><ORIGINAL>Exact text</ORIGINAL><INDEX>8</INDEX></ESP>"
            "<ESP><GRUP>MISC</GRUP><ID>00000003</ID><CHAMP>FULL</CHAMP><ORIGINAL>XML only</ORIGINAL><INDEX>9</INDEX></ESP>"
            "</DocumentElement>"
        )
        projection_rows = [
            {"grup": "MISC", "id": "00000002", "champ": "FULL", "original": "Exact text", "index": 8},
            {"grup": "MISC", "id": "00000001", "champ": "FULL", "original": "Old text", "index": 7},
            {"grup": "MISC", "id": "00000004", "champ": "FULL", "original": "Plugin only", "index": 10},
        ]
        mapped = _xml_projection_row_map(xml_root.findall("ESP"), projection_rows)
        self.assertEqual(mapped, [
            {"projection_index": 0, "xml_index": 1, "match": "exact_source"},
            {"projection_index": 1, "xml_index": 0, "match": "source_changed"},
            {"projection_index": 2, "xml_index": None, "match": "unmatched"},
        ])

    def test_xml_project_migration_reports_unmapped_row_without_requiring_order_match(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source_xml = root / "source.xml"
            source_plugin = root / "source.esp"
            binary = root / "bethesda-plugin-core.exe"
            work = root / "work"
            work.mkdir()
            source_plugin.write_bytes(b"synthetic-plugin")
            binary.write_bytes(b"worker-placeholder")
            xml_bytes = (
                b"<DocumentElement><ESP><GRUP>MISC</GRUP><ID>00000001</ID><EDID>One</EDID>"
                b"<CHAMP>FULL</CHAMP><ORIGINAL>One</ORIGINAL><INDEX>1</INDEX><IDSTEXTE>-1</IDSTEXTE>"
                b"<TRADUIT /></ESP></DocumentElement>"
            )
            source_xml.write_bytes(xml_bytes)
            shutil.copyfile(source_xml, work / "orig_backup.xml")
            manifest_bytes = json.dumps({"mod_xml": str(source_xml), "source_xml_sha256": hashlib.sha256(xml_bytes).hexdigest()}).encode("utf-8")
            (work / "manifest.json").write_bytes(manifest_bytes)

            def fake_extract(_binary: Path, requests: list[dict]) -> list[dict]:
                arguments = requests[0]["arguments"]
                row = {"entry_id": "c" * 64, "id": "00000001", "grup": "WEAP", "edid": "One", "champ": "FULL", "original": "One", "index": 1, "idstexte": -1}
                Path(arguments["package_path"]).write_text(json.dumps({"rows": [row], "package": {"entries": [{"id": row["entry_id"]}]}}), encoding="utf-8")
                Path(arguments["xml_path"]).write_text("<DocumentElement />", encoding="utf-8")
                return [{"extraction_complete": True}]

            with patch.object(plugin_project, "resolve_core_binary", return_value=binary), patch.object(
                plugin_project, "run_core_requests", side_effect=fake_extract
            ):
                result = plugin_project.migrate_xml_project_to_plugin(
                    _XmlTool(), game="oblivion", plugin_path=source_plugin, work_dir=work,
                    encoding="windows1252", core_binary=binary,
                )
            self.assertEqual(result["unmatched_projection_rows"], 1)
            self.assertNotEqual((work / "manifest.json").read_bytes(), manifest_bytes)
            metadata = json.loads((work / "state" / "plugin" / "project.json").read_text(encoding="utf-8"))
            row_map = json.loads(Path(metadata["xml_row_map_path"]).read_text(encoding="utf-8"))
            self.assertEqual(row_map["rows"][0]["match"], "unmatched")

    def test_plugin_project_lock_serializes_across_processes_and_releases_on_exit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / "work"
            child_code = (
                "import sys, time\n"
                "from translator.plugin_project import plugin_project_lock\n"
                "with plugin_project_lock(sys.argv[1]):\n"
                "    print('locked', flush=True)\n"
                "    time.sleep(3)\n"
            )
            child = subprocess.Popen(
                [sys.executable, "-c", child_code, str(work)],
                cwd=ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            )
            try:
                self.assertEqual(child.stdout.readline().strip(), "locked")
                with self.assertRaisesRegex(PluginProjectError, "plugin project is busy"):
                    with plugin_project_lock(work):
                        self.fail("second process unexpectedly acquired the project lock")
            finally:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
                if child.stdout is not None:
                    child.stdout.close()
                if child.stderr is not None:
                    child.stderr.close()
            with plugin_project_lock(work):
                self.assertTrue((work / "state" / "plugin" / ".project.lock").is_file())

    def test_game_aliases_map_to_core_profiles(self) -> None:
        expected = {
            "fo4": "fallout4",
            "FO3": "fallout3",
            "fnv": "vegas",
            "Oblivion": "oblivion",
            "skyrim": "skyrim",
            "mw": "morrowind",
        }
        for alias, game in expected.items():
            with self.subTest(alias=alias):
                self.assertEqual(core_game(alias), game)
        with self.assertRaises(PluginProjectError):
            core_game("unknown")

    def test_core_worker_batch_uses_real_plugin_when_local_corpus_is_available(self) -> None:
        paths_file = ROOT.parent / "bethesda-plugin-core" / "tests" / "corpus" / "local_paths.json"
        guards = Path(r"D:\Projects\ESP\oblivion\Guards.esp")
        if paths_file.is_file():
            paths = json.loads(paths_file.read_text(encoding="utf-8"))
            guards = Path(paths.get("paths", {}).get("obl.guards", guards))
        if not guards.is_file():
            self.skipTest("real local Oblivion Guards plugin is unavailable")
        binary = resolve_core_binary()
        response = run_core_requests(binary, [{
            "protocol_version": 1,
            "request_id": "plugin-project-real-inspect",
            "operation": "inspect",
            "arguments": {"game": "oblivion", "input_path": str(guards)},
        }])[0]
        self.assertEqual(response["game"], "oblivion")
        self.assertGreater(response["record_count"], 0)
        self.assertTrue(response["parse_complete"])

    def test_final_projection_maps_only_after_immutable_row_check(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            package_path = work / "projection.json"
            source_xml = work / "source.xml"
            final_xml = work / "final.xml"
            row = {
                "entry_id": "a" * 64,
                "id": "00000042",
                "grup": "MISC",
                "edid": "TestItem",
                "champ": "FULL",
                "original": "Old name",
                "traduit": "",
                "index": 1,
                "idstexte": -1,
            }
            package = {
                "rows": [row],
                "package": {"entries": [{"id": row["entry_id"], "translation": None}]},
            }
            package_path.write_text(json.dumps(package), encoding="utf-8")
            source_xml.write_text(
                "<DocumentElement><ESP><GRUP>MISC</GRUP><ID>00000042</ID><EDID>TestItem</EDID>"
                "<CHAMP>FULL</CHAMP><ORIGINAL>Old name</ORIGINAL><INDEX>1</INDEX><IDSTEXTE>-1</IDSTEXTE>"
                "<TRADUIT /></ESP></DocumentElement>",
                encoding="utf-8",
            )
            final_xml.write_text(
                "<DocumentElement><ESP><GRUP>MISC</GRUP><ID>00000042</ID><EDID>TestItem</EDID>"
                "<CHAMP>FULL</CHAMP><ORIGINAL>Old name</ORIGINAL><INDEX>1</INDEX><IDSTEXTE>-1</IDSTEXTE>"
                "<TRADUIT>Новое имя</TRADUIT></ESP></DocumentElement>",
                encoding="utf-8",
            )
            metadata = {
                "projection_package_path": str(package_path),
                "projection_package_sha256": __import__("hashlib").sha256(package_path.read_bytes()).hexdigest(),
                "source_xml_path": str(source_xml),
            }
            translated_path, count = _translated_projection_package(_XmlTool(), work, metadata, final_xml)
            translated = json.loads(translated_path.read_text(encoding="utf-8"))
            self.assertEqual(count, 1)
            self.assertEqual(translated["rows"][0]["traduit"], "Новое имя")
            self.assertEqual(translated["package"]["entries"][0]["translation"], "Новое имя")

            final_xml.write_text(final_xml.read_text(encoding="utf-8").replace("Old name", "Tampered"), encoding="utf-8")
            with self.assertRaisesRegex(PluginProjectError, "immutable ORIGINAL"):
                _translated_projection_package(_XmlTool(), work, metadata, final_xml)

    def test_queue_guard_binds_plugin_package_projection_and_companion_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / "work"
            state = work / "state" / "plugin"
            state.mkdir(parents=True)
            source = Path(temporary) / "source.esp"
            package = state / "projection.json"
            source_xml = state / "source.xml"
            table = Path(temporary) / "Strings.STRINGS"
            for path, content in ((source, b"plugin"), (package, b"package"), (source_xml, b"xml"), (table, b"strings")):
                path.write_bytes(content)
            metadata = {
                "schema_version": 1,
                "source_mode": "plugin",
                "source_plugin_path": str(source),
                "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                "projection_package_path": str(package),
                "projection_package_sha256": hashlib.sha256(package.read_bytes()).hexdigest(),
                "source_xml_path": str(source_xml),
                "source_xml_sha256": hashlib.sha256(source_xml.read_bytes()).hexdigest(),
                "localized_tables": [{
                    "kind": "strings",
                    "source_path": str(table),
                    "source_sha256": hashlib.sha256(table.read_bytes()).hexdigest(),
                }],
            }
            _write_json_atomic(state / "project.json", metadata)
            self.assertEqual(assert_plugin_source_current(work)["source_sha256"], metadata["source_sha256"])
            table.write_bytes(b"changed")
            with self.assertRaisesRegex(PluginProjectError, "localized source table changed"):
                assert_plugin_source_current(work)

    def test_update_preview_diff_uses_stable_record_field_identity(self) -> None:
        def projection(entries: list[tuple[int, str]]) -> dict:
            rows = []
            sidecar = []
            for form_id, text in entries:
                entry_id = f"{form_id:064x}"
                rows.append({"entry_id": entry_id, "grup": "MISC", "edid": f"Item{form_id}", "champ": "FULL", "original": text})
                sidecar.append({
                    "entry_id": entry_id,
                    "record": {
                        "format": "tes4",
                        "signature": list(b"MISC"),
                        "form_id": form_id,
                        "group_path": [],
                        "duplicate_ordinal": 0,
                    },
                    "field": {"signature": list(b"FULL"), "occurrence_index": 0},
                    "source_bytes": list(text.encode("utf-8")),
                })
            return {"rows": rows, "sidecar": sidecar}

        changes = compare_projection_packages(
            projection([(1, "same"), (2, "before"), (3, "removed")]),
            projection([(1, "same"), (2, "after"), (4, "added")]),
        )
        self.assertEqual(changes["unchanged"], 1)
        self.assertEqual(changes["changed"], 1)
        self.assertEqual(changes["added"], 1)
        self.assertEqual(changes["removed"], 1)
        self.assertEqual(changes["ambiguous"], 0)
        self.assertEqual(changes["match_confidence"]["stable_identity"], 2)

    def test_update_preview_uses_tes3_semantic_id_across_record_insertions(self) -> None:
        def projection(ordinal: int, semantic_id: str, text: str) -> dict:
            entry_id = f"{ordinal + 1:064x}"
            return {
                "rows": [{"entry_id": entry_id, "grup": "BOOK", "edid": semantic_id, "champ": "TEXT", "original": text}],
                "sidecar": [{
                    "entry_id": entry_id,
                    "record": {
                        "format": "tes3",
                        "signature": list(b"BOOK"),
                        "record_ordinal": ordinal,
                        "semantic_id": semantic_id,
                    },
                    "field": {"signature": list(b"TEXT"), "occurrence_index": 1},
                    "source_bytes": list(text.encode("utf-8")),
                }],
            }

        changes = compare_projection_packages(
            projection(12, "NAME:626f6f6b2d6964", "A page of text"),
            projection(13, "NAME:626f6f6b2d6964", "A page of text"),
        )
        self.assertEqual(changes["unchanged"], 1)
        self.assertEqual(changes["positional_unchanged"], 0)
        self.assertEqual(changes["match_confidence"]["stable_identity"], 1)

    def test_update_preview_marks_tes3_ordinal_matches_for_review(self) -> None:
        def projection(text: str) -> dict:
            return {
                "rows": [{"entry_id": "a" * 64, "grup": "LAND", "edid": "", "champ": "FULL", "original": text}],
                "sidecar": [{
                    "entry_id": "a" * 64,
                    "record": {"format": "tes3", "signature": list(b"LAND"), "record_ordinal": 42, "semantic_id": None},
                    "field": {"signature": list(b"FULL"), "occurrence_index": 0},
                    "source_bytes": list(text.encode("utf-8")),
                }],
            }

        changes = compare_projection_packages(projection("same"), projection("same"))
        self.assertEqual(changes["unchanged"], 0)
        self.assertEqual(changes["positional_unchanged"], 1)
        self.assertEqual(changes["match_confidence"]["positional_review"], 1)

    def test_update_preview_treats_context_change_as_translation_change(self) -> None:
        def projection(speaker: str) -> dict:
            return {
                "rows": [{"entry_id": "b" * 64, "grup": "INFO", "edid": "Topic", "champ": "NAM1", "original": "Same words"}],
                "sidecar": [{
                    "entry_id": "b" * 64,
                    "record": {
                        "format": "tes4",
                        "signature": list(b"INFO"),
                        "form_id": 0x01000001,
                        "group_path": [],
                        "duplicate_ordinal": 0,
                    },
                    "field": {"signature": list(b"NAM1"), "occurrence_index": 0},
                    "source_bytes": list(b"Same words\0"),
                    "context": [{"key": "dialogue_speaker_name", "value": speaker, "origin": "plugin", "confidence": "direct"}],
                }],
            }

        changes = compare_projection_packages(projection("Speaker A"), projection("Speaker B"))
        self.assertEqual(changes["unchanged"], 0)
        self.assertEqual(changes["changed"], 1)
        self.assertTrue(changes["changed_samples"][0]["context_changed"])

    def test_update_preview_counts_all_ambiguous_keys_beyond_sample_limit(self) -> None:
        def projection(prefix: str) -> dict:
            rows = []
            sidecar = []
            for index in range(9):
                for duplicate in range(2):
                    entry_id = f"{prefix}{index}{duplicate}".ljust(64, "0")
                    rows.append({"entry_id": entry_id, "grup": "MISC", "edid": f"duplicate-{index}", "champ": "FULL", "original": "same"})
                    sidecar.append({
                        "entry_id": entry_id,
                        "record": {"format": "tes4", "signature": list(b"MISC"), "form_id": index, "group_path": [], "duplicate_ordinal": 0},
                        "field": {"signature": list(b"FULL"), "occurrence_index": 0},
                        "source_bytes": list(b"same"),
                    })
            return {"rows": rows, "sidecar": sidecar}

        changes = compare_projection_packages(projection("a"), projection("b"), sample_limit=2)
        self.assertEqual(changes["ambiguous"], 9)
        self.assertEqual(changes["ambiguous_entries"], 36)
        self.assertEqual(len(changes["ambiguous_samples"]), 2)

    def test_remap_review_decisions_become_pending_bmt_reviews(self) -> None:
        old_id = "a" * 64
        new_id_a = "b" * 64
        new_id_b = "c" * 64
        old_projection = {
            "rows": [{"entry_id": old_id, "traduit": "Перевод"}],
            "package": {"entries": [{"id": old_id, "translation": "Перевод"}]},
        }
        new_projection = {
            "rows": [
                {"entry_id": new_id_a, "traduit": ""},
                {"entry_id": new_id_b, "traduit": ""},
            ],
            "package": {"entries": [{"id": new_id_a}, {"id": new_id_b}]},
        }
        report = {
            "new_source_sha256": "d" * 64,
            "history": {"remap_id": "e" * 64},
            "decisions": [
                {
                    "action": "review",
                    "reason_code": "ambiguous_match_requires_confirmation",
                    "old_entry_id": old_id,
                    "candidate_new_entry_ids": [new_id_a, new_id_b],
                },
                {"action": "transferred", "old_entry_id": old_id, "new_entry_id": new_id_a},
            ],
        }
        review_rows = plugin_project._plugin_remap_review_rows(report, old_projection, new_projection)
        self.assertEqual([row["idx"] for row in review_rows], [0, 1])
        self.assertEqual([row["translation"] for row in review_rows], ["Перевод", "Перевод"])
        self.assertTrue(all(row["status"] == "review" for row in review_rows))
        self.assertTrue(all(row["source"] == "plugin_update_remap" for row in review_rows))

    def test_review_merge_is_idempotent_and_preserves_existing_rows(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "reports" / "review.jsonl"
            existing = {"idx": 2, "status": "review", "reason": "existing"}
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(existing) + "\n", encoding="utf-8")
            addition = {"idx": 3, "status": "review", "reason": "plugin_update_remap"}
            plugin_project._merge_review_rows(path, [addition, addition])
            plugin_project._merge_review_rows(path, [addition])
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(rows, [existing, addition])

    def test_real_morrowind_plugin_start_and_update_preview_use_semantic_ids(self) -> None:
        core_repo = ROOT.parent / "bethesda-plugin-core"
        paths_file = core_repo / "tests" / "corpus" / "local_paths.json"
        if not paths_file.is_file():
            self.skipTest("local core corpus paths are unavailable")
        paths = json.loads(paths_file.read_text(encoding="utf-8"))
        plugin = Path(paths.get("paths", {}).get("mw.tr_factions", ""))
        if not plugin.is_file():
            self.skipTest("real local Morrowind plugin is unavailable")
        try:
            resolve_core_binary()
        except PluginProjectError:
            self.skipTest("Bethesda Plugin Core executable is unavailable")

        with tempfile.TemporaryDirectory(prefix="bmt-morrowind-update-test-") as temporary:
            root = Path(temporary)
            work = root / "work"
            updated_plugin = root / "TR_Factions.updated.esp"

            def tes3_subrecord(signature: bytes, data: bytes) -> bytes:
                return signature + len(data).to_bytes(4, "little") + data

            new_record_payload = b"".join((
                tes3_subrecord(b"NAME", b"BMT_Update_Synthetic_Book\0"),
                tes3_subrecord(b"FNAM", b"Synthetic Update Book\0"),
                tes3_subrecord(b"TEXT", b"This row was added for an update test.\0"),
            ))
            new_record = b"BOOK" + len(new_record_payload).to_bytes(4, "little") + bytes(8) + new_record_payload
            original_hash = sha256_file(plugin)
            updated_plugin.write_bytes(plugin.read_bytes() + new_record)
            start = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "bethesda_translate.py"),
                    "--game", "morrowind",
                    "plugin-start", "morrowind", str(plugin),
                    "--work", str(work),
                    "--encoding", "windows1251",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(start.returncode, 0, start.stdout + start.stderr)
            preview = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "bethesda_translate.py"),
                    "--game", "morrowind",
                    "plugin-update-preview",
                    "--work", str(work),
                    "--plugin-path", str(updated_plugin),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
            report = json.loads(preview.stdout)
            self.assertEqual(report["changes"]["unchanged"], 348)
            self.assertEqual(report["changes"]["match_confidence"]["stable_identity"], 348)
            self.assertEqual(report["changes"]["added"], 2)
            self.assertEqual(report["changes"]["positional_unchanged"], 0)
            self.assertEqual(report["changes"]["ambiguous"], 0)

            manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
            required_indices = manifest.get("translation_plan", {}).get("required_indices", [])
            if not required_indices:
                self.skipTest("real Morrowind plugin has no required translation rows")
            translated_idx = int(required_indices[0])
            source_rows = ET.parse(work / "orig_backup.xml").getroot().findall("ESP")
            manual_candidate = source_rows[translated_idx].findtext("ORIGINAL") or "Test translation"
            output_dir = work / "out"
            output_dir.mkdir(exist_ok=True)
            (output_dir / "carryover.json").write_text(
                json.dumps({str(translated_idx): manual_candidate}, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            new_work = root / "work-updated"
            apply = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "bethesda_translate.py"),
                    "--game", "morrowind",
                    "plugin-update",
                    "--work", str(work),
                    "--plugin-path", str(updated_plugin),
                    "--new-work", str(new_work),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(apply.returncode, 0, apply.stdout + apply.stderr)
            update_result = json.loads(apply.stdout)
            self.assertEqual(update_result["action"], "created")
            self.assertGreaterEqual(update_result["seeded_translations"], 1)
            self.assertTrue(new_work.is_dir())
            new_manifest = json.loads((new_work / "manifest.json").read_text(encoding="utf-8"))
            self.assertNotEqual(new_manifest["source_xml_sha256"], manifest["source_xml_sha256"])
            new_rows = ET.parse(new_work / "orig_backup.xml").getroot().findall("ESP")
            new_meta = json.loads((new_work / "state" / "plugin" / "project.json").read_text(encoding="utf-8"))
            new_projection = json.loads(Path(new_meta["projection_package_path"]).read_text(encoding="utf-8"))
            self.assertTrue(new_rows[translated_idx].findtext("TRADUIT"))
            self.assertEqual(new_rows[translated_idx].findtext("TRADUIT"), new_projection["rows"][translated_idx]["traduit"])
            self.assertEqual(sha256_file(plugin), original_hash)
            resumed_apply = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "bethesda_translate.py"),
                    "--game", "morrowind",
                    "plugin-update",
                    "--work", str(work),
                    "--plugin-path", str(updated_plugin),
                    "--new-work", str(new_work),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(resumed_apply.returncode, 0, resumed_apply.stdout + resumed_apply.stderr)
            self.assertEqual(json.loads(resumed_apply.stdout)["action"], "resumed")
            self.assertEqual(sha256_file(plugin), original_hash)

    def test_real_plugin_start_resume_and_source_change_guard(self) -> None:
        core_repo = ROOT.parent / "bethesda-plugin-core"
        paths_file = core_repo / "tests" / "corpus" / "local_paths.json"
        if not paths_file.is_file():
            self.skipTest("local core corpus paths are unavailable")
        paths = json.loads(paths_file.read_text(encoding="utf-8"))
        original = Path(paths.get("paths", {}).get("obl.guards", ""))
        if not original.is_file():
            self.skipTest("real local Oblivion plugin is unavailable")
        try:
            resolve_core_binary()
        except PluginProjectError:
            self.skipTest("Bethesda Plugin Core executable is unavailable")

        with tempfile.TemporaryDirectory(prefix="bmt-plugin-project-test-") as temporary:
            root = Path(temporary)
            plugin = root / "Guards.esp"
            shutil.copyfile(original, plugin)
            work = root / "work"
            mcp_output = io.StringIO()
            mcp = McpStdioServer(
                stdin=io.StringIO(),
                stdout=mcp_output,
                stderr=io.StringIO(),
                allowed_roots=[root],
            )
            self.addCleanup(mcp.worker.service.close_project)
            self.addCleanup(mcp.worker._close_plugin_core)

            def mcp_call(name: str, arguments: dict) -> dict:
                mcp_output.seek(0)
                mcp_output.truncate(0)
                mcp.handle_line(json.dumps({
                    "jsonrpc": "2.0",
                    "id": name,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                }))
                envelope = json.loads(mcp_output.getvalue())
                self.assertFalse(envelope["result"]["isError"], envelope["result"]["content"][0]["text"])
                body = json.loads(envelope["result"]["content"][0]["text"])
                self.assertTrue(body["ok"], body)
                return body["result"]

            command = [
                sys.executable,
                str(ROOT / "bethesda_translate.py"),
                "--game", "oblivion",
                "plugin-start", "oblivion", str(plugin),
                "--work", str(work),
                "--encoding", "windows1251",
                "--only", "entity",
            ]
            first_result = mcp_call("bmt_plugin_start", {
                "game": "oblivion",
                "plugin_path": str(plugin),
                "work_dir": str(work),
                "encoding": "windows1251",
                "only": ["entity"],
            })
            self.assertEqual(first_result["action"], "prepared")
            core_worker_pid = mcp.worker._plugin_core_client.process.pid
            manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["source_mode"], "plugin")
            metadata = json.loads((work / "state" / "plugin" / "project.json").read_text(encoding="utf-8"))
            self.assertTrue(Path(metadata["projection_package_path"]).is_file())

            resumed = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
            self.assertEqual(json.loads(resumed.stdout)["action"], "resume")

            submitted_count = 0
            for _ in range(100):
                next_result = subprocess.run(
                    [sys.executable, str(ROOT / "bethesda_translate.py"), "--game", "oblivion", "next-task", "--work", str(work), "--inline", "always", "--max-rows", "1000"],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                )
                self.assertEqual(next_result.returncode, 0, next_result.stdout + next_result.stderr)
                task = json.loads(next_result.stdout)
                if task.get("state") == "complete":
                    break
                payload = task.get("task_payload") or {}
                response = {
                    "task_id": payload.get("task_id") or task.get("task_id"),
                    "dispatch_id": payload.get("dispatch_id") or task.get("dispatch_id"),
                    "project_id": payload.get("project_id") or task.get("project_id"),
                    "source_xml_sha256": payload.get("source_xml_sha256") or task.get("source_xml_sha256"),
                    "translations": payload.get("targets") or {},
                }
                response_path = work / "state" / "integration-test-response.json"
                response_path.write_text(json.dumps(response, ensure_ascii=False), encoding="utf-8")
                submitted = subprocess.run(
                    [sys.executable, str(ROOT / "bethesda_translate.py"), "--game", "oblivion", "submit-task", "--work", str(work), "--task-id", str(response["task_id"]), "--response", str(response_path)],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                )
                self.assertEqual(submitted.returncode, 0, submitted.stdout + submitted.stderr)
                submitted_result = json.loads(submitted.stdout)
                self.assertEqual(submitted_result.get("rejected"), 0)
                if submitted_count == 0:
                    duplicate = subprocess.run(
                        [
                            sys.executable,
                            str(ROOT / "bethesda_translate.py"),
                            "--game", "oblivion",
                            "submit-task",
                            "--work", str(work),
                            "--task-id", str(response["task_id"]),
                            "--response", str(response_path),
                        ],
                        cwd=ROOT,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                    )
                    self.assertEqual(duplicate.returncode, 0, duplicate.stdout + duplicate.stderr)
                    self.assertEqual(json.loads(duplicate.stdout).get("status"), "already_closed")
                    self.assertEqual(json.loads(duplicate.stdout).get("rejected"), 0)
                submitted_count += 1
            else:
                self.fail("real plugin test exceeded the task-dispatch bound")

            output_plugin = root / "Guards.translated.esp"
            final_result = mcp_call("bmt_plugin_finalize", {"output_path": str(output_plugin)})
            self.assertEqual(mcp.worker._plugin_core_client.process.pid, core_worker_pid)
            self.assertTrue(final_result["output_verified"])
            self.assertTrue(Path(final_result["projection_package_path"]).is_file())
            self.assertTrue(output_plugin.is_file())
            self.assertEqual(sha256_file(plugin), metadata["source_sha256"])

            recovered_output = root / "Guards.recovered.esp"
            recovered_manifest_tag = hashlib.sha256(
                str(recovered_output.resolve()).encode("utf-8")
            ).hexdigest()[:16]
            recovered_manifest = (
                work / "state" / "plugin" / "output-manifests"
                / f"{recovered_output.name}.{recovered_manifest_tag}.json"
            )
            recovered_output.write_bytes(output_plugin.read_bytes())
            self.assertFalse(recovered_manifest.exists())
            recovered_finalize = mcp_call("bmt_plugin_finalize", {"output_path": str(recovered_output)})
            self.assertTrue(recovered_finalize["output_verified"])
            self.assertTrue(recovered_manifest.is_file())
            self.assertEqual(recovered_output.read_bytes(), output_plugin.read_bytes())

            old_core_client = mcp.worker._plugin_core_client
            old_core_client.process.kill()
            old_core_client.process.wait(timeout=5)
            self.assertIsNotNone(old_core_client.process.poll())
            retry_after_worker_restart = mcp_call("bmt_plugin_finalize", {"output_path": str(output_plugin)})
            self.assertTrue(retry_after_worker_restart["output_verified"])
            self.assertIsNot(mcp.worker._plugin_core_client, old_core_client)
            self.assertNotEqual(mcp.worker._plugin_core_client.process.pid, core_worker_pid)
            self.assertIsNone(mcp.worker._plugin_core_client.process.poll())
            restarted_core_pid = mcp.worker._plugin_core_client.process.pid
            self.assertTrue(output_plugin.is_file())

            preview = mcp_call("bmt_plugin_update_preview", {"work_dir": str(work), "plugin_path": str(output_plugin)})
            self.assertEqual(mcp.worker._plugin_core_client.process.pid, restarted_core_pid)
            self.assertGreater(preview["changes"]["changed"], 0)

            with plugin.open("ab") as stream:
                stream.write(b"changed")
            changed = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
            self.assertNotEqual(changed.returncode, 0)
            self.assertIn("source plugin changed", changed.stdout)
            next_task = subprocess.run(
                [sys.executable, str(ROOT / "bethesda_translate.py"), "--game", "oblivion", "next-task", "--work", str(work)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertNotEqual(next_task.returncode, 0)
            self.assertIn("source plugin changed", next_task.stderr + next_task.stdout)


if __name__ == "__main__":
    unittest.main()
