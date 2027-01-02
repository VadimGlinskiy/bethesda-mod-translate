"""Regression and integration tests for BMT-08, BMT-09, BMT-10, and BMT-12 (P1)."""
from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from translator.game_profiles import load_profiles_json, scoped_game_profile
from translator.service import ProjectService, discover_candidates, inspect_project
from translator.state import ProjectState
from translator.worker import WorkerError, WorkerServer

MIN_FO4_XML = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    "<DocumentElement>\n"
    "  <ESP><GRUP>INFO</GRUP><ID>00000001</ID><EDID>DialA</EDID><CHAMP>NAM1</CHAMP>"
    "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Hello vault dweller.</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
    "  <ESP><GRUP>MISC</GRUP><ID>00000002</ID><EDID>ItemB</EDID><CHAMP>FULL</CHAMP>"
    "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Old Key</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
    "</DocumentElement>\n"
)


def _prepare_project(base: Path, game: str = "fallout4", xml_text: str = MIN_FO4_XML) -> tuple[Path, Path]:
    base.mkdir(parents=True, exist_ok=True)
    xml = base / "TestMod.xml"
    xml.write_text(xml_text, encoding="utf-8")
    work = base / "work"
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(
        [sys.executable, str(ROOT / "bethesda_translate.py"), "--game", game, "start", str(xml), "--work", str(work)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=str(ROOT),
    )
    assert proc.returncode == 0, f"start failed for {game}: {proc.stderr}\n{proc.stdout}"
    return xml, work


def _make_worker() -> WorkerServer:
    return WorkerServer(
        stdin=io.StringIO(""),
        stdout=io.StringIO(),
        stderr=io.StringIO(),
        profiles=load_profiles_json(),
    )


class TestBmtP1(unittest.TestCase):
    def test_bmt08_scoped_profile_restores_on_exception_and_keeps_active_session(self) -> None:
        os.environ["BMT_GAME_ID"] = "skyrim"
        try:
            with self.assertRaises(RuntimeError):
                with scoped_game_profile("fallout4") as prof:
                    self.assertEqual(prof.game_id, "fallout4")
                    self.assertEqual(os.environ.get("BMT_GAME_ID"), "fallout4")
                    raise RuntimeError("boom")
            self.assertEqual(os.environ.get("BMT_GAME_ID"), "skyrim")
        finally:
            os.environ.pop("BMT_GAME_ID", None)

        with tempfile.TemporaryDirectory(prefix="bmt08_") as td:
            base = Path(td)
            _, work_a = _prepare_project(base / "a", game="fallout4")
            svc = ProjectService()
            sess_a = svc.open_project(work_a, game="fallout4", read_only=False)
            self.assertEqual(sess_a.game, "fallout4")
            self.assertIsNotNone(sess_a.profile)

            # Failing to open B (wrong game profile) must leave A active and consistent.
            _, work_b = _prepare_project(base / "b", game="skyrim")
            with self.assertRaises(ValueError):
                svc.open_project(work_b, game="fallout4", read_only=False)
            self.assertIs(svc.active, sess_a)
            self.assertTrue(svc.is_current(sess_a.generation, sess_a.project_id))

            # Stale generation rejected by worker.
            ws = _make_worker()
            ws.service = svc
            with self.assertRaises(WorkerError) as ctx:
                ws._task_next({"expected_generation": sess_a.generation + 99})
            self.assertEqual(ctx.exception.code, "conflict")

    def test_bmt09_sqlite_op_journal_path_independent_and_corrupt_legacy_fails(self) -> None:
        with tempfile.TemporaryDirectory(prefix="bmt09_") as td:
            base = Path(td)
            _, work = _prepare_project(base, game="fallout4")
            ws = _make_worker()
            ws._project_open({"work_dir": str(work), "game": "fallout4", "read_only": False})

            # Create two different temp files with identical JSON content.
            nxt = ws._task_next({"pack_scenes": True, "inline": True})
            data = nxt.get("data") or {}
            task_id = str(data.get("task_id") or "")
            self.assertTrue(task_id)
            targets = (data.get("task_payload") or {}).get("targets") or (data.get("task_payload") or {}).get("items") or []
            translations = {}
            for item in targets:
                if isinstance(item, dict):
                    k = str(item.get("key") or item.get("id") or item.get("idx") or "")
                    if k:
                        translations[k] = "Привет, выходец из Убежища."
            payload = {
                "project_id": data.get("project_id", ""),
                "source_xml_sha256": data.get("source_xml_sha256", ""),
                "task_id": task_id,
                "dispatch_id": data.get("dispatch_id", ""),
                "translations": translations,
            }
            p1 = base / "resp_one.json"
            p2 = base / "resp_two.json"
            p1.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            p2.write_text(json.dumps(payload, sort_keys=True, ensure_ascii=False, indent=2), encoding="utf-8")

            r1 = ws._task_submit({"task_id": task_id, "response_path": str(p1), "op_id": "op-1"})
            self.assertFalse(r1.get("replayed"))
            self.assertEqual(r1.get("status"), "accepted")

            # Same op_id + different temp path + same canonical JSON -> idempotent replay.
            r2 = ws._task_submit({"task_id": task_id, "response_path": str(p2), "op_id": "op-1"})
            self.assertTrue(r2.get("replayed"))
            self.assertEqual(r2.get("op_id"), "op-1")

            # Same op_id + different content -> conflict.
            p3 = base / "resp_diff.json"
            bad_payload = dict(payload, translations={"0": "Другой текст."})
            p3.write_text(json.dumps(bad_payload, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(WorkerError) as ctx:
                ws._task_submit({"task_id": task_id, "response_path": str(p3), "op_id": "op-1"})
            self.assertEqual(ctx.exception.code, "conflict")

            # Verify stored in SQLite worker_ops table.
            st = ProjectState(work)
            row = st.get_worker_op("op-1")
            self.assertIsNotNone(row)
            self.assertEqual(row["status"], "accepted")

            # Unknown op_id -> not_found.
            with self.assertRaises(WorkerError) as ctx_nf:
                ws._operation_status({"op_id": "op-missing"})
            self.assertEqual(ctx_nf.exception.code, "not_found")

            # Corrupt legacy worker_ops.json must NOT be treated as empty.
            leg = work / "state" / "worker_ops.json"
            leg.write_text("{corrupt json", encoding="utf-8")
            with self.assertRaises(WorkerError) as ctx_cor:
                ws._operation_status({"op_id": "op-other"})
            self.assertEqual(ctx_cor.exception.code, "internal_error")

    def test_failed_submit_records_failed_status_and_stderr(self) -> None:
        with tempfile.TemporaryDirectory(prefix="bmt_fail_op_") as td:
            base = Path(td)
            _, work = _prepare_project(base, game="fallout4")
            ws = _make_worker()
            ws._project_open({"work_dir": str(work), "game": "fallout4", "read_only": False})
            ws._task_next({"pack_scenes": True, "inline": True})
            bad = base / "bad.json"
            bad.write_text("{not json", encoding="utf-8")

            res = ws._task_submit({"task_id": "missing_task_id", "response_path": str(bad), "op_id": "op-fail-1"})
            self.assertEqual(res["returncode"], 3)
            self.assertEqual(res["status"], "failed")
            self.assertFalse(res["replayed"])
            self.assertTrue(res.get("error"))

            op = ws._operation_status({"op_id": "op-fail-1"})
            self.assertEqual(op["status"], "failed")
            self.assertIn("TASK ERROR", op["error_text"])
            self.assertEqual((op["outcome"] or {}).get("returncode"), 3)

            with self.assertRaises(WorkerError) as ctx:
                ws._task_submit({"task_id": "missing_task_id", "response_path": str(bad), "op_id": "op-fail-1"})
            self.assertEqual(ctx.exception.code, "conflict")

    def test_bmt10_crash_recovery_fault_injection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="bmt10_") as td:
            base = Path(td)
            _, work = _prepare_project(base, game="fallout4")
            ws = _make_worker()
            ws._project_open({"work_dir": str(work), "game": "fallout4", "read_only": False})
            nxt = ws._task_next({"pack_scenes": True, "inline": True})
            data = nxt.get("data") or {}
            task_id = str(data.get("task_id") or "")
            targets = (data.get("task_payload") or {}).get("targets") or (data.get("task_payload") or {}).get("items") or []
            translations = {
                str(item.get("key") or item.get("id") or item.get("idx")): "Тестовый перевод."
                for item in targets
                if isinstance(item, dict)
            }
            payload = {
                "project_id": data.get("project_id", ""),
                "source_xml_sha256": data.get("source_xml_sha256", ""),
                "task_id": task_id,
                "dispatch_id": data.get("dispatch_id", ""),
                "translations": translations,
            }
            ans = base / "ans.json"
            ans.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

            # Simulate crash right after translation commit before worker_ops marks accepted.
            def crash_after_commit(stage: str) -> None:
                if stage == "after_translation_commit":
                    raise RuntimeError("simulated crash")

            ws._fault_hook = crash_after_commit
            with self.assertRaises(RuntimeError):
                ws._task_submit({"task_id": task_id, "response_path": str(ans), "op_id": "op-crash", "next": True})

            # Reopen in a fresh WorkerServer and inspect operation.status -> pending (NOT not_found!).
            ws2 = _make_worker()
            ws2._project_open({"work_dir": str(work), "game": "fallout4", "read_only": True})
            status = ws2._operation_status({"op_id": "op-crash"})
            self.assertEqual(status["status"], "pending")

            # Blind retry under same op_id must be blocked with conflict until resolved.
            ws2._project_open({"work_dir": str(work), "game": "fallout4", "read_only": False})
            with self.assertRaises(WorkerError) as ctx:
                ws2._task_submit({"task_id": task_id, "response_path": str(ans), "op_id": "op-crash", "next": True})
            self.assertEqual(ctx.exception.code, "conflict")

    def test_bmt12_legacy_work_inspect_readonly_and_v3_migration(self) -> None:
        games = ["skyrim", "fallout4", "fallout3", "vegas", "oblivion", "morrowind"]
        with tempfile.TemporaryDirectory(prefix="bmt12_") as td:
            base = Path(td)
            for gid in games:
                legacy_dir = base / f"LegacyMod_{gid}_v1"
                state_dir = legacy_dir / "state"
                state_dir.mkdir(parents=True, exist_ok=True)
                src_sha = hashlib.sha256(MIN_FO4_XML.encode("utf-8")).hexdigest()
                (legacy_dir / "manifest.json").write_text(
                    json.dumps(
                        {
                            "game": gid,
                            "project_id": f"{gid}_legacy01",
                            "logical_mod_key": f"legacymod_{gid}",
                            "source_xml_sha256": src_sha,
                        }
                    ),
                    encoding="utf-8",
                )
                db = state_dir / "project.sqlite"
                conn = sqlite3.connect(str(db))
                try:
                    conn.executescript(
                        """
                        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                        CREATE TABLE tasks (task_id TEXT PRIMARY KEY, status TEXT NOT NULL);
                        INSERT INTO meta VALUES ('schema_version', '3');
                        INSERT INTO meta VALUES ('project_id', 'legacy_pid');
                        INSERT INTO meta VALUES ('game', '""" + gid + """');
                        INSERT INTO tasks VALUES ('t1', 'open');
                        """
                    )
                    conn.commit()
                finally:
                    conn.close()

                before_bytes = db.read_bytes()
                info = inspect_project(legacy_dir, game=gid)
                after_bytes = db.read_bytes()
                self.assertEqual(before_bytes, after_bytes, f"inspect mutated legacy db for {gid}")
                self.assertTrue(info["compatible"])
                self.assertEqual(info["game"], gid)
                self.assertEqual(info["stage"], "in_progress")

                # Migrating/reading via ProjectState adds worker_ops without losing meta.
                st = ProjectState(legacy_dir)
                self.assertIsNone(st.get_worker_op("nonexistent"))
                self.assertEqual(st.get_meta().get("project_id"), "legacy_pid")

            cands = discover_candidates(base, logical_mod_key="legacymod_")
            self.assertEqual(len(cands), 6)

    def test_tenth_person_scoped_profile_does_not_leak_bdd_source(self) -> None:
        cfg = load_profiles_json()
        with tempfile.TemporaryDirectory(prefix="bmt_10p_") as td:
            arch_sky = Path(td) / "BDD_SkyrimSE_EN-RU.xml.gz"
            arch_sky.write_bytes(b"fake")
            cfg["games"]["skyrim"]["bdd_path"] = str(Path(td) / "missing_sky.sqlite")
            cfg["games"]["skyrim"]["bdd_archive"] = str(arch_sky)
            os.environ.pop("BDD_SOURCE", None)
            os.environ.pop("BMT_BDD_FILE_NAME", None)
            with scoped_game_profile("skyrim", profiles=cfg):
                self.assertEqual(os.environ.get("BDD_SOURCE"), str(arch_sky))
                self.assertEqual(os.environ.get("BMT_BDD_FILE_NAME"), "BDD_SkyrimSE_EN-RU.xml.gz")
            self.assertIsNone(os.environ.get("BDD_SOURCE"))
            self.assertIsNone(os.environ.get("BMT_BDD_FILE_NAME"))
            # Subsequent profile must NOT inherit Skyrim's BDD archive.
            with scoped_game_profile("fallout4", profiles=cfg) as fo4:
                self.assertNotIn("skyrim", fo4.bdd_path.lower())

    def test_tenth_person_corrupt_sqlite_invalid_game_bad_gen_and_task_id(self) -> None:
        with tempfile.TemporaryDirectory(prefix="bmt_10p2_") as td:
            root = Path(td)
            wd = root / "w"
            (wd / "state").mkdir(parents=True)
            xml = root / "m.xml"
            xml.write_bytes(b"<DocumentElement/>")
            sha = hashlib.sha256(xml.read_bytes()).hexdigest()

            # 1. Corrupt sqlite must NOT report compatible=True
            (wd / "manifest.json").write_text(json.dumps({"game": "skyrim", "source_xml_sha256": sha}), encoding="utf-8")
            (wd / "state" / "project.sqlite").write_bytes(b"NOT_A_VALID_SQLITE_DB" * 10)
            r_cor = inspect_project(wd)
            self.assertFalse(r_cor["compatible"])
            self.assertIn("CORRUPT_SQLITE", r_cor["stop_reason"])

            # 2. Non-canonical manifest game (e.g. 123) must NOT report compatible=True
            (wd / "state" / "project.sqlite").unlink()
            (wd / "manifest.json").write_text(json.dumps({"game": 123, "source_xml_sha256": sha}), encoding="utf-8")
            r_bad_g = inspect_project(wd)
            self.assertFalse(r_bad_g["compatible"])
            self.assertIn("UNKNOWN_GAME_PROFILE", r_bad_g["stop_reason"])

            # 3. Worker bad expected_generation & task_id traversal -> bad_request (not internal_error)
            (wd / "manifest.json").write_text(json.dumps({"game": "skyrim", "project_id": "p1", "source_xml_sha256": sha}), encoding="utf-8")
            ws = _make_worker()
            ws._project_open({"work_dir": str(wd), "xml_path": str(xml), "game": "skyrim", "read_only": False})
            with self.assertRaises(WorkerError) as ctx_gen:
                ws._task_next({"expected_generation": "abc"})
            self.assertEqual(ctx_gen.exception.code, "bad_request")
            with self.assertRaises(WorkerError) as ctx_tid:
                ws._task_submit({"task_id": "../../escaped", "response": {"translations": {}}})
            self.assertEqual(ctx_tid.exception.code, "bad_request")
            with self.assertRaises(WorkerError) as ctx_lim:
                ws._glossary_lookup({"query": "key", "limit": "abc"})
            self.assertEqual(ctx_lim.exception.code, "bad_request")


if __name__ == "__main__":
    unittest.main()
