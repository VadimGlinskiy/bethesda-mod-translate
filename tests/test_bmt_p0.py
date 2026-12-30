"""Comprehensive P0 regression tests for BMT-01 through BMT-07."""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from translator.game_profiles import apply_game_profile, canonicalize_game_id
from translator.service import inspect_project
from translator.worker import WorkerServer

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bethesda_translate.py"
PROFILES = json.loads((ROOT / "games" / "profiles.json").read_text(encoding="utf-8"))


def _wcall(srv: WorkerServer, out: io.StringIO, req_id: str, method: str, params: dict) -> dict:
    before = out.tell()
    srv.handle_line(json.dumps({"request_id": req_id, "method": method, "params": params}))
    out.seek(before)
    msg = json.loads(out.read().strip())
    out.seek(0, io.SEEK_END)
    return msg


class BmtP0Tests(unittest.TestCase):
    def test_bmt02_canonicalize_aliases_and_rejects_empty_or_typo(self) -> None:
        cases = {
            "fo4": "fallout4",
            "fo3": "fallout3",
            "fnv": "vegas",
            "sky": "skyrim",
            "sse": "skyrim",
            "obl": "oblivion",
            "mw": "morrowind",
            "skyrim": "skyrim",
        }
        for raw, expected in cases.items():
            self.assertEqual(canonicalize_game_id(raw, profiles=PROFILES), expected)
        for bad in ("", "   ", "skyrm", "unknown_game"):
            with self.assertRaises(ValueError):
                canonicalize_game_id(bad, profiles=PROFILES)

    def test_bmt03_game_profile_mismatch_and_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wd = root / "work_obl"
            (wd / "state").mkdir(parents=True)
            xml = root / "obl.xml"
            xml.write_bytes(b"<DocumentElement/>")
            sha = hashlib.sha256(xml.read_bytes()).hexdigest()
            (wd / "manifest.json").write_text(
                json.dumps({"game": "oblivion", "source_xml_sha256": sha}),
                encoding="utf-8",
            )
            bad = inspect_project(wd, xml_path=xml, game="skyrim")
            self.assertFalse(bad["compatible"])
            self.assertIn("GAME_PROFILE_MISMATCH", bad["stop_reason"])

            # Conflicting manifest vs SQLite meta
            db = wd / "state" / "project.sqlite"
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO meta VALUES ('game', 'fallout4')")
            conn.execute("INSERT INTO meta VALUES ('project_id', 'pid_123')")
            conn.commit()
            conn.close()
            conf = inspect_project(wd, xml_path=xml)
            self.assertFalse(conf["compatible"])
            self.assertIn("GAME_PROFILE_CONFLICT", conf["stop_reason"])
            self.assertEqual(conf["project_id"], "pid_123")

    def test_bmt01_04_05_fo4_worker_rules_project_id_and_read_only_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            xml = root / "fo4_mod.xml"
            xml.write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                "<DocumentElement>\n"
                "  <ESP><GRUP>INFO</GRUP><ID>00000001</ID><EDID>E1</EDID><CHAMP>NAM1</CHAMP>"
                "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Hello from Vault 111.</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
                "</DocumentElement>\n",
                encoding="utf-8",
            )
            wd = root / "work_fo4"
            p_start = subprocess.run(
                [sys.executable, str(CLI), "--game", "fo4", "start", str(xml), "--work", str(wd)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_start.returncode, 0, f"{p_start.stdout}\n{p_start.stderr}")

            # Open with a different game first in the same process to prove dynamic switching works (BMT-01)
            apply_game_profile("skyrim", profiles=PROFILES)

            out = io.StringIO()
            srv = WorkerServer(stdin=io.StringIO(), stdout=out, stderr=io.StringIO(), profiles=PROFILES)

            # BMT-03: wrong game rejected before opening
            bad_open = _wcall(srv, out, "o0", "project.open", {"work_dir": str(wd), "xml_path": str(xml), "game": "skyrim", "read_only": True})
            self.assertFalse(bad_open["ok"])
            self.assertIn("GAME_PROFILE_MISMATCH", bad_open["error"]["message"])

            # Open read_only=True with explicit fallout4
            r_ro = _wcall(srv, out, "o1", "project.open", {"work_dir": str(wd), "xml_path": str(xml), "game": "fo4", "read_only": True})
            self.assertTrue(r_ro["ok"], r_ro)
            # BMT-04: project_id MUST be non-empty from SQLite meta table
            pid = r_ro["result"]["session"]["project_id"]
            self.assertTrue(bool(pid), f"expected non-empty project_id, got: {r_ro}")

            # BMT-05: task.next MUST be blocked in read_only mode
            r_blocked = _wcall(srv, out, "n0", "task.next", {"pack_scenes": True, "inline": True})
            self.assertFalse(r_blocked["ok"])
            self.assertEqual(r_blocked["error"]["code"], "conflict")

            # Reopen with read_only=False -> task.next succeeds with Fallout 4 RU rules (NOT Skyrim RU!)
            r_rw = _wcall(srv, out, "o2", "project.open", {"work_dir": str(wd), "xml_path": str(xml), "game": "fallout4", "read_only": False})
            self.assertTrue(r_rw["ok"], r_rw)
            self.assertEqual(r_rw["result"]["session"]["project_id"], pid)

            r_next = _wcall(srv, out, "n1", "task.next", {"pack_scenes": True, "inline": True})
            self.assertTrue(r_next["ok"], r_next)
            self.assertEqual(r_next["result"]["returncode"], 0, r_next)
            task_data = r_next["result"]["data"]
            payload_str = json.dumps(task_data, ensure_ascii=False)
            self.assertIn("Fallout 4 RU", payload_str, f"expected Fallout 4 RU rules, got: {payload_str[:400]}")
            self.assertNotIn("Skyrim RU", payload_str)
            self.assertEqual(task_data.get("project_id"), pid)

    def test_bmt07_switch_all_six_profiles_in_one_pid(self) -> None:
        from translator import text_utils
        order = [
            ("skyrim", "Skyrim RU", True),
            ("oblivion", "1C Oblivion", True),
            ("fallout4", "Fallout 4 RU", False),
            ("morrowind", "1C/Akella Morrowind", True),
            ("vegas", "1C Fallout: New Vegas", False),
            ("fallout3", "1C Fallout 3", True),
            ("skyrim", "Skyrim RU", True),
        ]
        for gid, label, has_forbidden in order:
            prof = apply_game_profile(gid, profiles=PROFILES)
            self.assertEqual(prof.game_id, gid)
            self.assertEqual(prof.label, label)
            self.assertEqual(bool(text_utils.FORBIDDEN_GLYPHS), has_forbidden, f"glyph mismatch on {gid}")
            if "translator.eet_tool_impl" in sys.modules:
                tool = sys.modules["translator.eet_tool_impl"]
                self.assertEqual(tool.GAME_ID, gid)
                self.assertEqual(tool.GAME_LABEL, label)
                self.assertEqual(tool.CP1251, prof.cp1251)


if __name__ == "__main__":
    unittest.main()
