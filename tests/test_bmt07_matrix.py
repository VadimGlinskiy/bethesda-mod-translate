"""BMT-07 end-to-end matrix across all six Bethesda game profiles in one PID."""
from __future__ import annotations

import copy
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from translator.game_profiles import load_profiles_json, scoped_game_profile
from translator.worker import WorkerServer

CLI = ROOT / "bethesda_translate.py"

GAME_CASES: list[dict[str, Any]] = [
    {
        "game": "skyrim",
        "label": "Skyrim RU",
        "encoding": "utf-8",
        "term_ru": "Железный ключ",
        "dial_ru": "Вот твой Железный ключ - береги его.",
        "orig_dial": "Here is your Iron Key - keep it safe.",
        "script_grup": "INFO",
        "script_champ": "SCTX",
        "script_val": "SetStage MQ01 10",
        "has_forbidden": True,
    },
    {
        "game": "fallout4",
        "label": "Fallout 4 RU",
        "encoding": "utf-8",
        "term_ru": "Железный ключ (FO4)",
        "dial_ru": "Держи «Железный ключ» — он твой, всё верно.",
        "orig_dial": "Take the Iron Key - it is yours.",
        "script_grup": "INFO",
        "script_champ": "SCTX",
        "script_val": "SetStage MQ101 20",
        "has_forbidden": False,
    },
    {
        "game": "fallout3",
        "label": "1C Fallout 3",
        "encoding": "cp1251",
        "term_ru": "Железный ключ (FO3)",
        "dial_ru": "Возьми \"Железный ключ\" — путь открыт.",
        "orig_dial": "Take the Iron Key - the way is open.",
        "script_grup": "INFO",
        "script_champ": "SCTX",
        "script_val": "SetStage MQ01 30",
        "has_forbidden": True,
    },
    {
        "game": "vegas",
        "label": "1C Fallout: New Vegas",
        "encoding": "cp1251",
        "term_ru": "Железный ключ (FNV)",
        "dial_ru": "Вот «Железный ключ» — пустыня ждёт.",
        "orig_dial": "Here is the Iron Key - the Mojave awaits.",
        "script_grup": "INFO",
        "script_champ": "SCTX",
        "script_val": "SetStage VMQ01 10",
        "has_forbidden": False,
    },
    {
        "game": "oblivion",
        "label": "1C Oblivion",
        "encoding": "cp1251",
        "term_ru": "Железный ключ (OBL)",
        "dial_ru": "Возьми \"Железный ключ\" - ворота открыты.",
        "orig_dial": "Take the Iron Key - the gate is open.",
        "script_grup": "SCPT",
        "script_champ": "SCTX",
        "script_val": "Begin TestScript\nEnd TestScript",
        "has_forbidden": True,
    },
    {
        "game": "morrowind",
        "label": "1C/Akella Morrowind",
        "encoding": "cp1251",
        "term_ru": "Железный ключ (MW)",
        "dial_ru": "Вот твой Железный ключ, %PCName.",
        "orig_dial": "Here is your Iron Key, %PCName.",
        "script_grup": "SCPT",
        "script_champ": "SCTX",
        "script_val": "Begin TestScript\nEnd TestScript",
        "has_forbidden": True,
    },
]


def _create_test_bdd(path: Path, orig: str, trad: str) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            """
            CREATE TABLE bdd (
                grup TEXT, champ TEXT, edid TEXT,
                orig TEXT, orig_norm TEXT, orig_lower TEXT, trad TEXT
            )
            """
        )
        conn.execute(
            "INSERT INTO bdd VALUES ('MISC', 'FULL', 'TestIronKey', ?, ?, ?, ?)",
            (orig, orig.lower(), orig.lower(), trad),
        )
        conn.commit()
    finally:
        conn.close()


def _build_xml(case: dict[str, Any]) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<DocumentElement>\n"
        f"  <ESP><GRUP>INFO</GRUP><ID>00000001</ID><EDID>DialA</EDID><CHAMP>NAM1</CHAMP>"
        f"<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>{case['orig_dial']}</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
        "  <ESP><GRUP>MISC</GRUP><ID>00000002</ID><EDID>KeyItem</EDID><CHAMP>FULL</CHAMP>"
        "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Iron Key</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
        f"  <ESP><GRUP>{case['script_grup']}</GRUP><ID>00000003</ID><EDID>GuardScript</EDID>"
        f"<CHAMP>{case['script_champ']}</CHAMP><INDEX>0</INDEX><STATUS>0</STATUS>"
        f"<ORIGINAL>{case['script_val']}</ORIGINAL><TRADUIT>{case['script_val']}</TRADUIT></ESP>\n"
        "</DocumentElement>\n"
    )


def _wcall(srv: WorkerServer, out: io.StringIO, rid: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
    before = out.tell()
    srv.handle_line(json.dumps({"request_id": rid, "method": method, "params": params}))
    out.seek(before)
    msg = json.loads(out.read().strip())
    out.seek(0, io.SEEK_END)
    return msg


def _extract_translations(task_data: dict[str, Any], case: dict[str, Any]) -> dict[str, str]:
    """Build deterministic valid translations matching whatever keys next-task returned."""
    payload = task_data.get("task_payload") or task_data
    out: dict[str, str] = {}
    items = payload.get("items") or payload.get("targets") or payload.get("records") or []
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            k = str(item.get("key") or item.get("id") or item.get("idx") or "")
            if not k:
                continue
            orig = str(item.get("orig") or item.get("original") or item.get("text") or "")
            if "Iron Key" in orig and len(orig) > 12:
                out[k] = case["dial_ru"]
            elif "Iron Key" in orig:
                out[k] = case["term_ru"]
            else:
                out[k] = case["dial_ru"]
    return out


class TestBmt07SixProfileMatrix(unittest.TestCase):
    def test_full_six_profile_matrix_in_single_worker_pid(self) -> None:
        base_profiles = load_profiles_json()
        test_profiles = copy.deepcopy(base_profiles)

        with tempfile.TemporaryDirectory(prefix="bmt07_matrix_") as td:
            root = Path(td)
            bdds: dict[str, Path] = {}
            for case in GAME_CASES:
                gid = case["game"]
                bdd_path = root / f"bdd_{gid}.sqlite"
                _create_test_bdd(bdd_path, "Iron Key", case["term_ru"])
                bdds[gid] = bdd_path
                test_profiles["games"][gid]["bdd_path"] = str(bdd_path)

            out = io.StringIO()
            srv = WorkerServer(stdin=io.StringIO(), stdout=out, stderr=io.StringIO(), profiles=test_profiles)

            for i, case in enumerate(GAME_CASES):
                gid = case["game"]
                mod_dir = root / f"mod_{gid}"
                mod_dir.mkdir()
                xml = mod_dir / f"Test_{gid}.xml"
                xml.write_text(_build_xml(case), encoding="utf-8")
                work = mod_dir / "work"
                out_xml = mod_dir / f"Test_{gid}_ru.xml"

                # 1. Real CLI start with isolated per-game BDD
                env = os.environ.copy()
                env["PYTHONUTF8"] = "1"
                env["BDD_SOURCE"] = str(bdds[gid])
                p_start = subprocess.run(
                    [sys.executable, str(CLI), "--game", gid, "start", str(xml), "--work", str(work)],
                    capture_output=True, text=True, encoding="utf-8", env=env, cwd=str(ROOT),
                )
                self.assertEqual(p_start.returncode, 0, f"CLI start failed for {gid}: {p_start.stderr}\n{p_start.stdout}")

                # Verify manifest persisted canonical game & non-empty project_id
                mf = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
                self.assertEqual(mf.get("game"), gid)
                self.assertTrue(bool(mf.get("project_id")), f"empty manifest project_id for {gid}")

                # 2. Worker inspect -> open(rw) -> next -> verify rules/project_id -> submit(next=True) -> close -> reopen -> finalize
                r_insp = _wcall(srv, out, f"{i}_insp", "project.inspect", {"work_dir": str(work), "xml_path": str(xml), "game": gid})
                self.assertTrue(r_insp["ok"], r_insp)
                self.assertTrue(r_insp["result"]["compatible"], r_insp)

                r_open = _wcall(srv, out, f"{i}_open", "project.open", {"work_dir": str(work), "xml_path": str(xml), "game": gid, "read_only": False})
                self.assertTrue(r_open["ok"], r_open)
                pid = r_open["result"]["session"]["project_id"]
                self.assertTrue(bool(pid), f"empty session project_id for {gid}")
                self.assertEqual(r_open["result"]["session"]["game"], gid)
                self.assertEqual(r_open["result"]["session"]["encoding"], case["encoding"])

                r_next = _wcall(srv, out, f"{i}_next", "task.next", {"pack_scenes": True, "inline": True})
                self.assertTrue(r_next["ok"], r_next)
                self.assertEqual(r_next["result"]["returncode"], 0, r_next)
                ndata = r_next["result"]["data"]
                blob = json.dumps(ndata, ensure_ascii=False)
                self.assertIn(case["label"], blob, f"wrong game label in task for {gid}: {blob[:300]}")
                self.assertEqual(ndata.get("project_id"), pid)

                # Submit task (single batch covers the 2 translatable rows; script row is protected)
                task_id = str(ndata.get("task_id") or "")
                self.assertTrue(task_id)
                translations = _extract_translations(ndata, case)
                if translations:
                    ans = {
                        "project_id": pid,
                        "source_xml_sha256": ndata.get("source_xml_sha256", ""),
                        "task_id": task_id,
                        "dispatch_id": ndata.get("dispatch_id", ""),
                        "translations": translations,
                    }
                    r_sub = _wcall(
                        srv, out, f"{i}_sub", "task.submit",
                        {"task_id": task_id, "response": ans, "op_id": f"bmt07_{gid}", "next": True},
                    )
                    self.assertTrue(r_sub["ok"], r_sub)

                r_prog = _wcall(srv, out, f"{i}_prog", "progress", {})
                self.assertTrue(r_prog["ok"], r_prog)

                _wcall(srv, out, f"{i}_close", "project.close", {})
                r_reopen = _wcall(srv, out, f"{i}_reopen", "project.open", {"work_dir": str(work), "xml_path": str(xml), "game": gid, "read_only": False})
                self.assertTrue(r_reopen["ok"], r_reopen)
                self.assertEqual(r_reopen["result"]["session"]["project_id"], pid)

                r_fin = _wcall(srv, out, f"{i}_fin", "finalize", {"xml_path": str(xml), "output_path": str(out_xml), "dry_run": True})
                self.assertTrue(r_fin["ok"], r_fin)
                _wcall(srv, out, f"{i}_close2", "project.close", {})

            # 3. Switch order skyrim -> oblivion -> fallout4 -> morrowind -> vegas -> fallout3 -> skyrim with scoped_game_profile
            from translator import text_utils
            seq = ["skyrim", "oblivion", "fallout4", "morrowind", "vegas", "fallout3", "skyrim"]
            by_id = {c["game"]: c for c in GAME_CASES}
            for gid in seq:
                with scoped_game_profile(gid, profiles=test_profiles) as prof:
                    self.assertEqual(prof.game_id, gid)
                    self.assertEqual(prof.label, by_id[gid]["label"])
                    self.assertEqual(prof.encoding, by_id[gid]["encoding"])
                    self.assertEqual(prof.bdd_path, str(bdds[gid]))
                    self.assertEqual(bool(text_utils.FORBIDDEN_GLYPHS), by_id[gid]["has_forbidden"])


if __name__ == "__main__":
    unittest.main()
