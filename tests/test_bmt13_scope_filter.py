"""Comprehensive tests for BMT-13 temporary category scope filtering."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from translator.game_profiles import load_profiles_json
from translator.scope_filter import (
    ScopeError,
    build_scope_summary,
    narrow_scope,
    normalize_only_scope,
    validate_scope_prepared,
)
from translator.worker import WorkerServer

REPO_ROOT = Path(__file__).resolve().parents[1]
CLI_PY = REPO_ROOT / "bethesda_translate.py"

SYNTH_FULL_XML = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    "<DocumentElement>\n"
    "  <ESP><GRUP>MISC</GRUP><ID>00000001</ID><EDID>KeyItem</EDID><CHAMP>FULL</CHAMP>"
    "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Iron Key</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
    "  <ESP><GRUP>DIAL</GRUP><ID>00000002</ID><EDID>GreetDial</EDID><CHAMP>FULL</CHAMP>"
    "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Greetings</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
    "  <ESP><GRUP>INFO</GRUP><ID>00000003</ID><EDID>GreetDial</EDID><CHAMP>NAM1</CHAMP>"
    "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Safe travels, friend.</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
    "  <ESP><GRUP>BOOK</GRUP><ID>00000004</ID><EDID>LoreNote</EDID><CHAMP>DESC</CHAMP>"
    "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Long forgotten note about the north tower.</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
    "</DocumentElement>\n"
)


def _wcall(srv: WorkerServer, out: io.StringIO, rid: str, method: str, params: dict) -> dict:
    pos = out.tell()
    srv.handle_line(json.dumps({"request_id": rid, "method": method, "params": params}, ensure_ascii=False))
    out.seek(pos)
    return json.loads(out.readline())


class Bmt13ScopeFilterTests(unittest.TestCase):
    def test_normalization_and_errors(self):
        self.assertEqual(normalize_only_scope(["quest", "book", "books"]), ("book", "quest"))
        self.assertEqual(normalize_only_scope("dial, ENT, book"), ("book", "dialogue", "entity"))
        self.assertIsNone(normalize_only_scope(None, present=False))
        for bad, present in ((None, True), ([], True), ([""], True), ("", True), (["bogus"], True), (123, True)):
            with self.assertRaises(ScopeError) as ctx:
                normalize_only_scope(bad, present=present)
            self.assertEqual(ctx.exception.code, "invalid_scope")

    def test_validate_prepared_and_narrowing(self):
        manifest = {"only_kinds": ["entity"]}
        with self.assertRaises(ScopeError) as ctx:
            validate_scope_prepared(manifest, ("book", "entity"))
        self.assertEqual(ctx.exception.code, "scope_not_prepared")
        self.assertEqual(ctx.exception.details["missing"], ["book"])

        self.assertEqual(narrow_scope(("book", "quest"), ("book",)), ("book",))
        with self.assertRaises(ScopeError) as ctx2:
            narrow_scope(("book",), ("book", "quest"))
        self.assertEqual(ctx2.exception.code, "scope_mismatch")

    def test_scope_summary_states(self):
        cats = {
            "entity": {"required": 5, "validated": 5, "remaining": 0, "review": 0, "status": "complete"},
            "book": {"required": 2, "validated": 2, "remaining": 0, "review": 0, "status": "complete"},
            "dialogue": {"required": 3, "validated": 1, "remaining": 2, "review": 0, "status": "in_progress"},
        }
        s_part = build_scope_summary(cats, requested=("book",), effective=("book",))
        self.assertEqual(s_part["stage"], "complete_partial")
        self.assertEqual(s_part["reason"], "requested_scope_complete")

        s_empty = build_scope_summary({"entity": cats["entity"]}, requested=("script",), effective=("script",))
        self.assertEqual(s_empty["stage"], "empty_prepared")

    def test_worker_e2e_temporary_only_workflow(self):
        profiles = load_profiles_json()
        with tempfile.TemporaryDirectory(prefix="bmt13_") as td:
            base = Path(td)
            xml = base / "mod.xml"
            work = base / "work"
            xml.write_text(SYNTH_FULL_XML, encoding="utf-8")

            prep = subprocess.run(
                [sys.executable, str(CLI_PY), "--game", "fallout4", "start", str(xml), "--work", str(work)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(REPO_ROOT),
            )
            self.assertEqual(prep.returncode, 0, prep.stderr)
            manifest_before = (work / "manifest.json").read_bytes()

            out = io.StringIO()
            srv = WorkerServer(stdout=out, stderr=io.StringIO(), profiles=profiles)

            # 1. Request book before entity is finished -> blocked (never issues entity!)
            r_open = _wcall(srv, out, "1", "project.open", {"work_dir": str(work), "xml_path": str(xml), "game": "fallout4", "read_only": False, "only": ["book"]})
            self.assertTrue(r_open["ok"], r_open)
            pid = r_open["result"]["session"]["project_id"]

            r_blk = _wcall(srv, out, "2", "task.next", {"inline": True})
            self.assertTrue(r_blk["ok"], r_blk)
            self.assertEqual(r_blk["result"]["data"]["state"], "blocked")
            self.assertEqual(r_blk["result"]["data"]["stop_reason"], "entity_stage_pending")

            # 2. Cannot widen session scope via task.next(only=["entity","book"])
            r_wide = _wcall(srv, out, "3", "task.next", {"only": ["entity", "book"]})
            self.assertFalse(r_wide["ok"])
            self.assertEqual(r_wide["error"]["code"], "scope_mismatch")

            # 3. Reopen with only=["entity"], finish entity -> stops with complete_partial!
            r_open_ent = _wcall(srv, out, "4", "project.open", {"work_dir": str(work), "xml_path": str(xml), "game": "fallout4", "read_only": False, "only": ["entity"]})
            self.assertTrue(r_open_ent["ok"], r_open_ent)
            r_ent = _wcall(srv, out, "5", "task.next", {"inline": True})
            self.assertEqual(r_ent["result"]["data"]["state"], "ready")
            self.assertEqual(r_ent["result"]["data"]["kind"], "entity")
            ent_data = r_ent["result"]["data"]
            ent_targets = (ent_data.get("task_payload") or {}).get("targets") or {}
            r_sub_ent = _wcall(srv, out, "6", "task.submit", {
                "task_id": ent_data["task_id"],
                "op_id": "bmt13_ent",
                "next": True,
                "response": {
                    "task_id": ent_data["task_id"],
                    "dispatch_id": ent_data.get("dispatch_id", ""),
                    "project_id": pid,
                    "translations": {k: "Железный ключ" for k in ent_targets},
                },
            })
            self.assertTrue(r_sub_ent["ok"], r_sub_ent)
            nxt_after_ent = r_sub_ent["result"]["data"].get("next_task") or {}
            self.assertEqual(nxt_after_ent.get("state"), "complete_partial")
            self.assertEqual(nxt_after_ent.get("stop_reason"), "requested_scope_complete")

            # 4. Reopen with only=["book"], translate book -> stops with complete_partial (does NOT start dialogue!)
            r_open_bk = _wcall(srv, out, "7", "project.open", {"work_dir": str(work), "xml_path": str(xml), "game": "fallout4", "read_only": False, "only": ["book"]})
            self.assertTrue(r_open_bk["ok"], r_open_bk)
            r_bk = _wcall(srv, out, "8", "task.next", {"inline": True})
            self.assertEqual(r_bk["result"]["data"]["state"], "ready")
            self.assertEqual(r_bk["result"]["data"]["kind"], "book")
            bk_data = r_bk["result"]["data"]
            bk_targets = (bk_data.get("task_payload") or {}).get("targets") or {}
            r_sub_bk = _wcall(srv, out, "9", "task.submit", {
                "task_id": bk_data["task_id"],
                "op_id": "bmt13_bk",
                "next": True,
                "response": {
                    "task_id": bk_data["task_id"],
                    "dispatch_id": bk_data.get("dispatch_id", ""),
                    "project_id": pid,
                    "translations": {k: "Давно забытая записка о северной башне." for k in bk_targets},
                },
            })
            self.assertTrue(r_sub_bk["ok"], r_sub_bk)
            nxt_after_bk = r_sub_bk["result"]["data"].get("next_task") or {}
            self.assertEqual(nxt_after_bk.get("state"), "complete_partial")

            # 5. Reopen WITHOUT only -> resumes dialogue!
            r_open_all = _wcall(srv, out, "10", "project.open", {"work_dir": str(work), "xml_path": str(xml), "game": "fallout4", "read_only": False})
            self.assertTrue(r_open_all["ok"], r_open_all)
            self.assertIsNone(r_open_all["result"]["session"]["only_scope"])
            r_dl = _wcall(srv, out, "11", "task.next", {"inline": True})
            self.assertEqual(r_dl["result"]["data"]["state"], "ready")
            self.assertEqual(r_dl["result"]["data"]["kind"], "dialogue")

            # 6. Active dialogue task + request only=["book"] -> active_task_scope_conflict!
            r_conf = _wcall(srv, out, "12", "task.next", {"only": ["book"]})
            self.assertTrue(r_conf["ok"], r_conf)
            self.assertEqual(r_conf["result"]["data"]["state"], "conflict")
            self.assertEqual(r_conf["result"]["data"]["error_code"], "active_task_scope_conflict")
            self.assertEqual(r_conf["result"]["data"]["active_kind"], "dialogue")

            # 7. manifest.json bytes completely untouched!
            self.assertEqual((work / "manifest.json").read_bytes(), manifest_before)


if __name__ == "__main__":
    unittest.main()
