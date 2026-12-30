"""Tests for WM-02 read-only project discovery, safe opening, and session guards."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from translator.service import ProjectService, discover_candidates, inspect_project


def _make_work(root: Path, name: str, *, project_id: str, xml_bytes: bytes, logical_key: str = "mymod") -> Path:
    wd = root / name
    wd.mkdir(parents=True, exist_ok=True)
    sha = hashlib.sha256(xml_bytes).hexdigest()
    (wd / "manifest.json").write_text(
        json.dumps(
            {
                "game": "skyrim",
                "project_id": project_id,
                "logical_mod_key": logical_key,
                "source_xml_sha256": sha,
                "scope": ["dialogue"],
            }
        ),
        encoding="utf-8",
    )
    return wd


class Wm02ServiceTests(unittest.TestCase):
    def test_inspect_is_read_only_and_detects_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            xml_a = root / "A.xml"
            xml_b = root / "B.xml"
            xml_a.write_bytes(b"<DocumentElement><A/></DocumentElement>")
            xml_b.write_bytes(b"<DocumentElement><B/></DocumentElement>")
            wd = _make_work(root, "work_a", project_id="p_a", xml_bytes=xml_a.read_bytes())

            before = {p.relative_to(wd).as_posix(): p.read_bytes() for p in wd.rglob("*") if p.is_file()}
            ok_info = inspect_project(wd, xml_path=xml_a)
            self.assertTrue(ok_info["compatible"])
            self.assertEqual(ok_info["project_id"], "p_a")
            self.assertEqual(ok_info["game"], "skyrim")

            bad_info = inspect_project(wd, xml_path=xml_b)
            self.assertFalse(bad_info["compatible"])
            self.assertEqual(bad_info["stop_reason"], "source_xml_mismatch")
            after = {p.relative_to(wd).as_posix(): p.read_bytes() for p in wd.rglob("*") if p.is_file()}
            self.assertEqual(before, after)

    def test_discover_candidates_finds_suffixed_and_versioned_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw = b"<DocumentElement/>"
            _make_work(root, "mymod_v1", project_id="p1", xml_bytes=raw, logical_key="mymod")
            _make_work(root, "mymod_old_suffix", project_id="p2", xml_bytes=raw, logical_key="mymod")
            _make_work(root, "other_mod", project_id="p3", xml_bytes=raw, logical_key="other")

            found = discover_candidates(root, logical_mod_key="mymod")
            self.assertEqual({f["project_id"] for f in found}, {"p1", "p2"})

    def test_session_switch_invalidates_stale_generation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw_a = b"<DocumentElement><A/></DocumentElement>"
            raw_b = b"<DocumentElement><B/></DocumentElement>"
            wd_a = _make_work(root, "work_a", project_id="p_a", xml_bytes=raw_a)
            wd_b = _make_work(root, "work_b", project_id="p_b", xml_bytes=raw_b)

            svc = ProjectService()
            s_a = svc.open_project(wd_a, read_only=True)
            self.assertTrue(svc.is_current(s_a.generation, "p_a"))

            s_b = svc.open_project(wd_b, read_only=True)
            self.assertFalse(svc.is_current(s_a.generation, "p_a"))
            self.assertFalse(s_a.active)
            self.assertTrue(svc.is_current(s_b.generation, "p_b"))

            svc.close_project()
            self.assertFalse(svc.is_current(s_b.generation, "p_b"))


if __name__ == "__main__":
    unittest.main()
