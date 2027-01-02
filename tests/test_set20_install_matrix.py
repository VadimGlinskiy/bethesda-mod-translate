"""SET-20: isolated install/repair/remove matrix.

Every client profile uses a temporary HOME/USERPROFILE, config and backup
directory. No test reads or writes the user's real client configs.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from translator.game_profiles import load_profiles_json
from translator.setup.bdd_check import check_bdd_status
from translator.setup.config_editor import _atomic_write_text, update_jsonc_mcp
from translator.setup.engine import run_setup
from translator.setup.lifecycle import run_remove, run_repair

REPO_ROOT = Path(__file__).resolve().parents[1]
PROFILES = load_profiles_json()
SERVER = "bethesda-mod-translate"
AGENTS = ["opencode", "codex", "claude-code", "gemini-cli"]


def _env(home: Path) -> dict[str, str]:
    return {"HOME": str(home), "USERPROFILE": str(home)}


def _hash_tree(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            rel = p.relative_to(root).as_posix()
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _make_work_project(work: Path) -> None:
    (work / "state").mkdir(parents=True)
    (work / "out").mkdir(parents=True)
    (work / "manifest.json").write_text(json.dumps({
        "game": "fallout4",
        "project_id": "proj_matrix_1",
        "logical_mod_key": "LondonWorldSpace",
        "source_xml_sha256": "a" * 64,
    }), encoding="utf-8")
    db = work / "state" / "project.sqlite"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO meta VALUES ('project_id', 'proj_matrix_1')")
    conn.execute("INSERT INTO meta VALUES ('game', 'fallout4')")
    conn.commit()
    conn.close()
    (work / "state" / "glossary_decisions.json").write_text("[]", encoding="utf-8")
    (work / "out" / "ent_0001.json").write_text('{"0": "Стена"}', encoding="utf-8")


class Set20InstallMatrixTests(unittest.TestCase):
    def test_01_all_clients_stay_inside_isolated_home(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home, cwd, mods = root / "home", root / "proj", root / "mods"
            cwd.mkdir(parents=True)
            mods.mkdir()
            res = run_setup(
                REPO_ROOT, profiles=PROFILES, agents=AGENTS, allowed_roots=[str(mods)],
                verify_stdio=False, home=home, cwd=cwd, env=_env(home), backup_root=root / "bak",
            )
            self.assertTrue(res["ok"], res)
            for cid, info in res["clients"].items():
                self.assertTrue(Path(info["config_path"]).resolve().is_relative_to(home.resolve()), cid)
                self.assertTrue(Path(info["skill_dir"]).resolve().is_relative_to(home.resolve()), cid)

    def test_02_clean_then_repeat_install_keeps_one_entry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home, cwd, mods = root / "home", root / "proj", root / "mods"
            cwd.mkdir(parents=True)
            mods.mkdir()
            kw = dict(profiles=PROFILES, agents=["opencode"], allowed_roots=[str(mods)],
                      verify_stdio=False, home=home, cwd=cwd, env=_env(home), backup_root=root / "bak")
            self.assertTrue(run_setup(REPO_ROOT, **kw)["ok"])
            self.assertTrue(run_setup(REPO_ROOT, **kw)["ok"])
            cfg = home / ".config" / "opencode" / "opencode.json"
            data = json.loads(cfg.read_text(encoding="utf-8"))
            mcp = data["mcp"]
            container = mcp["servers"] if isinstance(mcp.get("servers"), dict) else mcp
            own = [k for k in container if "bethesda" in k]
            self.assertEqual(own, [SERVER])

    def test_03_foreign_server_survives_setup_repair_remove(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home, cwd, mods = root / "home", root / "proj", root / "mods"
            cwd.mkdir(parents=True)
            mods.mkdir()
            cfg = home / ".config" / "opencode" / "opencode.json"
            cfg.parent.mkdir(parents=True)
            cfg.write_text(json.dumps({"mcp": {"rea": {"type": "local", "command": ["node", "rea.mjs"]}}}), encoding="utf-8")

            self.assertTrue(run_setup(
                REPO_ROOT, profiles=PROFILES, agents=["opencode"], allowed_roots=[str(mods)],
                verify_stdio=False, home=home, cwd=cwd, env=_env(home), backup_root=root / "bak",
            )["ok"])
            self.assertIn("rea", json.loads(cfg.read_text(encoding="utf-8"))["mcp"])

            rep = run_repair(REPO_ROOT, agents=["opencode"], verify_stdio=False,
                             home=home, cwd=cwd, env=_env(home), backup_root=root / "bak")
            self.assertTrue(rep["ok"], rep)
            self.assertIn("rea", json.loads(cfg.read_text(encoding="utf-8"))["mcp"])

            rem = run_remove(REPO_ROOT, agents=["opencode"], home=home, cwd=cwd,
                             env=_env(home), backup_root=root / "bak")
            self.assertTrue(rem["ok"], rem)
            mcp = json.loads(cfg.read_text(encoding="utf-8"))["mcp"]
            self.assertIn("rea", mcp)
            self.assertNotIn(SERVER, mcp)

    def test_04_corrupt_config_is_not_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home, cwd, mods = root / "home", root / "proj", root / "mods"
            cwd.mkdir(parents=True)
            mods.mkdir()
            cfg = home / ".config" / "opencode" / "opencode.json"
            cfg.parent.mkdir(parents=True)
            cfg.write_text("{ this is : not json ,,, ", encoding="utf-8")
            before = cfg.read_bytes()
            res = run_setup(
                REPO_ROOT, profiles=PROFILES, agents=["opencode"], allowed_roots=[str(mods)],
                verify_stdio=False, home=home, cwd=cwd, env=_env(home), backup_root=root / "bak",
            )
            self.assertFalse(res["ok"])
            self.assertEqual(cfg.read_bytes(), before)

    def test_05_readonly_config_fails_safely_without_corruption(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home, cwd, mods = root / "home", root / "proj", root / "mods"
            cwd.mkdir(parents=True)
            mods.mkdir()
            cfg = home / ".config" / "opencode" / "opencode.json"
            cfg.parent.mkdir(parents=True)
            cfg.write_text(json.dumps({"mcp": {"rea": {"command": ["node"]}}}), encoding="utf-8")
            before = cfg.read_bytes()
            os.chmod(cfg, stat.S_IREAD)
            try:
                res = run_setup(
                    REPO_ROOT, profiles=PROFILES, agents=["opencode"], allowed_roots=[str(mods)],
                    verify_stdio=False, home=home, cwd=cwd, env=_env(home), backup_root=root / "bak",
                )
                self.assertFalse(res["ok"])
                self.assertEqual(cfg.read_bytes(), before)
            finally:
                os.chmod(cfg, stat.S_IWRITE)

    def test_06_concurrent_modification_guard_rejects_stale_sha(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "config.json"
            f.write_text('{"a": 1}', encoding="utf-8")
            with self.assertRaises(RuntimeError):
                _atomic_write_text(f, '{"a": 2}', expected_sha256="0" * 64)
            self.assertEqual(json.loads(f.read_text(encoding="utf-8"))["a"], 1)

    def test_07_cyrillic_and_spaces_in_paths(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "Дом пользователя" / "home"
            cwd = root / "Рабочая папка" / "project with spaces"
            mods = root / "Папка модов" / "Mods with spaces"
            cwd.mkdir(parents=True)
            mods.mkdir(parents=True)
            res = run_setup(
                REPO_ROOT, profiles=PROFILES, agents=["opencode"], allowed_roots=[str(mods)],
                verify_stdio=False, home=home, cwd=cwd, env=_env(home), backup_root=root / "bak",
            )
            self.assertTrue(res["ok"], res)
            cfg = home / ".config" / "opencode" / "opencode.json"
            raw = cfg.read_text(encoding="utf-8")
            self.assertIn("Папка модов", raw)
            self.assertIn("Mods with spaces", raw)
            skill = home / ".config" / "opencode" / "skills" / SERVER
            self.assertTrue((skill / "SKILL.md").is_file())

    def test_08_user_work_project_unchanged_by_setup_repair_remove(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home, cwd = root / "home", root / "proj"
            cwd.mkdir(parents=True)
            work = root / "work" / "LondonWorldSpace_AC4EA662"
            _make_work_project(work)
            before = _hash_tree(work)

            kw = dict(profiles=PROFILES, agents=["opencode"], allowed_roots=[str(root)],
                      verify_stdio=False, home=home, cwd=cwd, env=_env(home), backup_root=root / "bak")
            self.assertTrue(run_setup(REPO_ROOT, **kw)["ok"])
            self.assertTrue(run_repair(
                REPO_ROOT, agents=["opencode"], verify_stdio=False,
                home=home, cwd=cwd, env=_env(home), backup_root=root / "bak",
            )["ok"])
            self.assertTrue(run_remove(
                REPO_ROOT, agents=["opencode"], home=home, cwd=cwd,
                env=_env(home), backup_root=root / "bak",
            )["ok"])
            self.assertEqual(_hash_tree(work), before)

    def test_09_dry_run_creates_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home, cwd, mods = root / "home", root / "proj", root / "mods"
            cwd.mkdir(parents=True)
            mods.mkdir()
            res = run_setup(
                REPO_ROOT, profiles=PROFILES, agents=["opencode"], allowed_roots=[str(mods)],
                dry_run=True, verify_stdio=False, home=home, cwd=cwd, env=_env(home), backup_root=root / "bak",
            )
            self.assertTrue(res["ok"], res)
            self.assertFalse((home / ".config" / "opencode" / "opencode.json").exists())
            self.assertFalse((home / ".config" / "opencode" / "skills" / SERVER).exists())

    def test_10_exclusive_file_lock_returns_write_failed_and_cleans_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = root / "opencode.json"
            original = json.dumps({"mcp": {"other": {"type": "local", "command": ["other"]}}}, indent=2) + "\n"
            cfg.write_text(original, encoding="utf-8")
            with mock.patch("translator.setup.config_editor.os.replace", side_effect=PermissionError("locked")):
                res = update_jsonc_mcp(
                    cfg,
                    server_name="bethesda_mod_translate",
                    command_argv=["python", "bethesda_translate.py", "mcp", "--stdio"],
                    schema_mode="opencode_v1",
                )
            self.assertFalse(res["ok"])
            self.assertEqual(res["error"]["code"], "write_failed")
            self.assertEqual(cfg.read_text(encoding="utf-8"), original)
            self.assertEqual(list(root.glob("*.tmp")), [])

    def test_11_first_index_bdd_from_gzip_archive(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            arch = root / "BDD_Test.xml.gz"
            db = root / "bdd.sqlite"
            xml = (
                '<?xml version="1.0" encoding="utf-8"?>'
                "<DocumentElement>"
                "<BDD><GRUP>MISC</GRUP><CHAMP>FULL</CHAMP><EDID>IronKey</EDID>"
                "<ORIGINAL>Iron Key</ORIGINAL><TRADUIT>Железный ключ</TRADUIT><INDEX>0</INDEX></BDD>"
                "</DocumentElement>"
            ).encode("utf-8")
            with gzip.open(arch, "wb") as fh:
                fh.write(xml)
            self.assertEqual(
                check_bdd_status("oblivion", {"bdd_path": str(db), "bdd_archive": str(arch)})["status"],
                "archive_available",
            )
            proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "bethesda_translate.py"),
                    "--game", "oblivion",
                    "index-bdd",
                    "--bdd", str(arch),
                    "--db", str(db),
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            st = check_bdd_status("oblivion", {"bdd_path": str(db), "bdd_archive": str(arch)}, probe_query="Iron Key")
            self.assertEqual(st["status"], "ready")
            self.assertEqual(st["row_count"], 1)
            self.assertEqual(st["probe_status"], "matched")


if __name__ == "__main__":
    unittest.main()
