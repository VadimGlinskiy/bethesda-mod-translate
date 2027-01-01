from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from translator.mod_update import resolve_update_work_dir
from translator.work_revision import discover_latest_work_revision


def _write_xml_work(
    work_dir: Path,
    *,
    source_path: Path,
    source_sha256: str,
    game: str = "oblivion",
    parent_work: Path | None = None,
    pending: bool = False,
) -> None:
    work_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "game": game,
        "logical_mod_key": "Better Cities",
        "mod_xml": str(source_path),
        "source_xml_sha256": source_sha256,
    }
    (work_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    if parent_work is not None:
        state = work_dir / "state"
        state.mkdir(exist_ok=True)
        request = {
            "schema_version": 1,
            "game": game,
            "logical_mod_key": "Better Cities",
            "previous_work": str(parent_work.resolve()),
            "new_source_path": str(source_path.resolve()),
            "new_source_xml_sha256": source_sha256,
            "status": "pending" if pending else "complete",
        }
        (state / "update_request.json").write_text(json.dumps(request), encoding="utf-8")
        if not pending:
            report = {
                "previous": {"previous_work": str(parent_work.resolve())},
                "new_source_xml_sha256": source_sha256,
            }
            (work_dir / "update_report.json").write_text(json.dumps(report), encoding="utf-8")


def _write_plugin_work(work_dir: Path, *, source_path: Path, source_sha256: str, game: str = "fallout4") -> None:
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / "manifest.json").write_text(json.dumps({"game": game}), encoding="utf-8")
    metadata_dir = work_dir / "state" / "plugin"
    metadata_dir.mkdir(parents=True)
    (metadata_dir / "project.json").write_text(json.dumps({
        "game": game,
        "source_plugin_path": str(source_path),
        "source_sha256": source_sha256,
    }), encoding="utf-8")


class WorkRevisionDiscoveryTests(unittest.TestCase):
    def test_selects_highest_numeric_revision_instead_of_lexicographic_order(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "work"
            root.mkdir()
            source = Path(temporary) / "Better Cities_ABCDEF12.xml"
            source.write_text("new source", encoding="utf-8")
            sha = "f" * 64
            names = ("Better Cities_ABCDEF12", "Better Cities", "Better Cities_v2", "Better Cities_v10")
            for name in names:
                _write_xml_work(root / name, source_path=source, source_sha256="a" * 64)

            result = discover_latest_work_revision(root, source, game="obl", source_kind="xml")

            self.assertEqual(result["status"], "previous_project")
            self.assertEqual(Path(result["selected_work_dir"]).name, "Better Cities_v10")
            self.assertEqual(result["selection_basis"], "numeric_revision_suffix")
            self.assertNotEqual(result["source_sha256"], sha)

    def test_update_ancestry_selects_latest_and_pending_revision_reports_resume_target(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "work"
            root.mkdir()
            v1_xml = Path(temporary) / "Better Cities_AAAAAAAA.xml"
            v2_xml = Path(temporary) / "Better Cities_BBBBBBBB.xml"
            v1_xml.write_text("v1", encoding="utf-8")
            v2_xml.write_text("v2", encoding="utf-8")
            v1 = root / "Better Cities_11111111"
            v2 = root / "Better Cities"
            _write_xml_work(v1, source_path=v1_xml, source_sha256="1" * 64)
            v2_sha = hashlib.sha256(v2_xml.read_bytes()).hexdigest()
            _write_xml_work(v2, source_path=v2_xml, source_sha256=v2_sha, parent_work=v1, pending=True)

            result = discover_latest_work_revision(root, v2_xml, game="oblivion", source_kind="xml")

            self.assertEqual(result["status"], "resume_update")
            self.assertEqual(Path(result["previous_work"]).name, v1.name)
            self.assertEqual(Path(result["target_work_dir"]).name, v2.name)
            self.assertTrue(result["source_matches_selected"])

    def test_update_path_resolver_reuses_marker_before_manifest_exists(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            work_root = root / "work"
            old_xml = root / "Better Cities_AAAAAAAA.xml"
            new_xml = root / "Better Cities_BBBBBBBB.xml"
            old_xml.write_text("v1", encoding="utf-8")
            new_xml.write_text("v2", encoding="utf-8")
            old_work = work_root / "Better Cities_AAAAAAAA"
            old_work.mkdir(parents=True)
            previous_sha = hashlib.sha256(old_xml.read_bytes()).hexdigest()
            (old_work / "orig_backup.xml").write_text("v1", encoding="utf-8")
            (old_work / "manifest.json").write_text(json.dumps({
                "game": "oblivion",
                "logical_mod_key": "Better Cities",
                "mod_xml": str(old_xml),
                "source_xml_sha256": previous_sha,
            }), encoding="utf-8")
            target = work_root / "Better Cities"
            request_dir = target / "state"
            request_dir.mkdir(parents=True)
            (request_dir / "update_request.json").write_text(json.dumps({
                "previous_work": str(old_work.resolve()),
                "previous_source_xml_sha256": previous_sha,
                "new_source_xml_sha256": hashlib.sha256(new_xml.read_bytes()).hexdigest(),
            }), encoding="utf-8")

            self.assertEqual(resolve_update_work_dir(old_work, new_xml), target.resolve())

    def test_ambiguous_custom_work_names_are_not_guessed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "work"
            root.mkdir()
            source = Path(temporary) / "Better Cities_ABCDEF12.xml"
            source.write_text("new source", encoding="utf-8")
            for name in ("Better Cities copy A", "Better Cities copy B"):
                _write_xml_work(root / name, source_path=source, source_sha256="a" * 64)

            result = discover_latest_work_revision(root, source, game="oblivion", source_kind="xml")

            self.assertEqual(result["status"], "ambiguous")
            self.assertEqual(len(result["candidates"]), 2)
            self.assertEqual(result["selected_work_dir"], "")

    def test_filters_by_game_and_source_kind(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "work"
            root.mkdir()
            source = Path(temporary) / "Better Cities_ABCDEF12.xml"
            source.write_text("source", encoding="utf-8")
            _write_xml_work(root / "Better Cities", source_path=source, source_sha256="a" * 64, game="skyrim")

            result = discover_latest_work_revision(root, source, game="oblivion", source_kind="xml")

            self.assertEqual(result["status"], "not_found")
            self.assertEqual(result["candidates"], [])

    def test_selects_latest_plugin_revision(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "work"
            root.mkdir()
            old_plugin = Path(temporary) / "old" / "Better Cities.esm"
            new_plugin = Path(temporary) / "new" / "Better Cities.esm"
            old_plugin.parent.mkdir()
            new_plugin.parent.mkdir()
            old_plugin.write_bytes(b"plugin v1")
            new_plugin.write_bytes(b"plugin v4")
            _write_plugin_work(root / "Better Cities", source_path=old_plugin, source_sha256="1" * 64)
            _write_plugin_work(root / "Better Cities_v2", source_path=old_plugin, source_sha256="2" * 64)
            _write_plugin_work(root / "Better Cities_v3", source_path=old_plugin, source_sha256="3" * 64)

            result = discover_latest_work_revision(root, new_plugin, game="fallout4", source_kind="plugin")

            self.assertEqual(result["status"], "previous_project")
            self.assertEqual(Path(result["selected_work_dir"]).name, "Better Cities_v3")
            self.assertEqual(result["selection_basis"], "numeric_revision_suffix")

    def test_exact_old_source_resumes_its_own_project_when_newer_revision_exists(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "work"
            root.mkdir()
            old_xml = Path(temporary) / "Better Cities_AAAAAAAA.xml"
            new_xml = Path(temporary) / "Better Cities_BBBBBBBB.xml"
            old_xml.write_text("old source", encoding="utf-8")
            new_xml.write_text("new source", encoding="utf-8")
            old_hash = hashlib.sha256(old_xml.read_bytes()).hexdigest()
            new_hash = hashlib.sha256(new_xml.read_bytes()).hexdigest()
            _write_xml_work(root / "Better Cities_v2", source_path=old_xml, source_sha256=old_hash)
            _write_xml_work(
                root / "Better Cities_v10",
                source_path=new_xml,
                source_sha256=new_hash,
                parent_work=root / "Better Cities_v2",
            )

            result = discover_latest_work_revision(root, old_xml, game="oblivion", source_kind="xml")

            self.assertEqual(result["status"], "resume_project")
            self.assertEqual(Path(result["resume_work_dir"]).name, "Better Cities_v2")
            self.assertEqual(result["selection_basis"], "exact_source_hash")

    def test_pending_plugin_update_is_discovered_from_request_marker(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "work"
            root.mkdir()
            old_plugin = Path(temporary) / "Better Cities.esm"
            new_plugin = Path(temporary) / "new" / "Better Cities.esm"
            old_plugin.write_bytes(b"plugin v1")
            new_plugin.parent.mkdir()
            new_plugin.write_bytes(b"plugin v2")
            previous = root / "Better Cities"
            _write_plugin_work(
                previous,
                source_path=old_plugin,
                source_sha256=hashlib.sha256(old_plugin.read_bytes()).hexdigest(),
            )
            target = root / "Better Cities_v2"
            marker_dir = target / "state" / "plugin"
            marker_dir.mkdir(parents=True)
            new_hash = hashlib.sha256(new_plugin.read_bytes()).hexdigest()
            (marker_dir / "update-request.json").write_text(json.dumps({
                "game": "fallout4",
                "logical_mod_key": "Better Cities",
                "previous_work": str(previous.resolve()),
                "new_plugin_path": str(new_plugin.resolve()),
                "new_source_sha256": new_hash,
            }), encoding="utf-8")

            result = discover_latest_work_revision(root, new_plugin, game="fo4", source_kind="plugin")

            self.assertEqual(result["status"], "resume_update")
            self.assertEqual(Path(result["previous_work"]).name, previous.name)
            self.assertEqual(Path(result["target_work_dir"]).name, target.name)


if __name__ == "__main__":
    unittest.main()
