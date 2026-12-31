"""Isolated tests for SET-01..SET-12: bundle, runtime, registry, config editors, backup/rollback, setup, doctor, stdio probe, and BDD statuses."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from translator.game_profiles import load_profiles_json
from translator.setup.bdd_check import check_all_bdds, check_bdd_status
from translator.setup.bundle import SKILL_BUNDLE_FILES, install_skill_bundle, verify_skill_bundle
from translator.setup.config_editor import (
    BackupTransaction,
    strip_jsonc_comments,
    update_jsonc_mcp,
    update_toml_mcp,
)
from translator.setup.engine import run_doctor, run_setup
from translator.setup.probe import probe_mcp_stdio
from translator.setup.registry import detect_clients
from translator.setup.runtime import _is_windows_store_stub, discover_runtime

REPO_ROOT = Path(__file__).resolve().parents[1]


class SetP0Tests(unittest.TestCase):
    def test_set01_self_contained_bundle_install_and_verify(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "skill"
            dry = install_skill_bundle(REPO_ROOT, target, engine_command=["python", "bethesda_translate.py"], dry_run=True)
            self.assertTrue(dry["ok"])
            self.assertFalse(target.exists())

            res = install_skill_bundle(REPO_ROOT, target, engine_command=["python", str(REPO_ROOT / "bethesda_translate.py")])
            self.assertTrue(res["ok"], res)
            ver = verify_skill_bundle(target)
            self.assertEqual(ver["status"], "ready", ver)
            self.assertEqual(ver["missing_files"], [])
            self.assertEqual(ver["broken_links"], [])
            for rel in SKILL_BUNDLE_FILES:
                self.assertTrue((target / rel).is_file(), rel)
            self.assertTrue((target / "engine.json").is_file())

    def test_set02_runtime_discovery_empty_path_and_store_stub(self):
        self.assertTrue(_is_windows_store_stub(r"C:\Users\u\AppData\Local\Microsoft\WindowsApps\python.exe"))
        self.assertFalse(_is_windows_store_stub(r"C:\Python312\python.exe"))

        with tempfile.TemporaryDirectory() as td:
            fake_exe = Path(td) / "broken.exe"
            fake_exe.write_bytes(b"not-a-valid-exe")
            bad = discover_runtime(REPO_ROOT, explicit_path=fake_exe)
            self.assertEqual(bad.status, "broken")

        # Empty PATH should still find current Python interpreter
        ok = discover_runtime(REPO_ROOT, prefer_exe=False, env={"PATH": ""})
        self.assertEqual(ok.status, "ready", ok.to_dict())
        self.assertEqual(ok.kind, "python")

    def test_set03_registry_detection_is_read_only(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            (home / ".codex").mkdir(parents=True)
            (home / ".codex" / "config.toml").write_text("", encoding="utf-8")
            (home / ".config" / "opencode").mkdir(parents=True)
            det = detect_clients(home=home, cwd=Path(td), env={"HOME": str(home), "OPENCODE": "1"})
            self.assertEqual(det["current_client"], "opencode")
            by_id = {c["id"]: c for c in det["clients"]}
            self.assertEqual(by_id["codex"]["state"], "installed")
            self.assertEqual(by_id["opencode"]["state"], "stale_or_unconfigured")
            self.assertEqual(by_id["claude-code"]["state"], "absent")

    def test_set04_toml_and_jsonc_safe_editors(self):
        with tempfile.TemporaryDirectory() as td:
            # TOML preserves comments & other servers, idempotent on second write
            toml_path = Path(td) / "config.toml"
            toml_path.write_text(
                '# user comment\r\n[mcp_servers.other]\r\ncommand = "npx"\r\nargs = ["-y", "foo"]\r\n',
                encoding="utf-8",
                newline="",
            )
            r1 = update_toml_mcp(toml_path, server_name="bethesda_mod_translate", command="python", args=["bethesda_translate.py", "mcp", "--stdio"])
            self.assertTrue(r1["ok"] and r1["changed"], r1)
            raw1 = toml_path.read_bytes()
            self.assertIn(b"# user comment", raw1)
            self.assertIn(b"[mcp_servers.other]", raw1)
            self.assertIn(b"\r\n", raw1)
            r2 = update_toml_mcp(toml_path, server_name="bethesda_mod_translate", command="python", args=["bethesda_translate.py", "mcp", "--stdio"])
            self.assertTrue(r2["ok"] and not r2["changed"], r2)
            self.assertEqual(toml_path.read_bytes(), raw1)

            # Conflict detection on foreign entry
            foreign = Path(td) / "foreign.toml"
            foreign.write_text('[mcp_servers.bethesda_mod_translate]\ncommand = "other-tool"\nargs = []\n', encoding="utf-8")
            rc = update_toml_mcp(foreign, server_name="bethesda_mod_translate", command="python", args=["bethesda_translate.py", "mcp"])
            self.assertFalse(rc["ok"])
            self.assertEqual(rc["error"]["code"], "server_name_conflict")

            # JSONC comment stripping & refusal to overwrite commented file
            j_comm = Path(td) / "opencode.jsonc"
            j_comm.write_text('{\n  // keep me\n  "mcp": {"servers": {}}\n}\n', encoding="utf-8")
            self.assertIn('"mcp"', strip_jsonc_comments(j_comm.read_text(encoding="utf-8")))
            rj = update_jsonc_mcp(j_comm, server_name="bethesda-mod-translate", command_argv=["python", "bethesda_translate.py", "mcp", "--stdio"], schema_mode="opencode_auto")
            self.assertFalse(rj["ok"])
            self.assertEqual(rj["error"]["code"], "jsonc_comments_present")

            # OpenCode 1.x vs 2.x auto-detection
            oc1 = Path(td) / "oc1.json"
            oc1.write_text(json.dumps({"mcp": {"other": {"type": "local", "command": ["npx", "x"]}}}), encoding="utf-8")
            r_oc1 = update_jsonc_mcp(oc1, server_name="bethesda-mod-translate", command_argv=["python", "bethesda_translate.py", "mcp", "--stdio"], schema_mode="opencode_auto")
            self.assertTrue(r_oc1["ok"] and r_oc1["schema"] == "opencode_v1", r_oc1)

            oc2 = Path(td) / "oc2.json"
            oc2.write_text(json.dumps({"mcp": {"servers": {"other": {"type": "local", "command": ["npx", "x"]}}}}), encoding="utf-8")
            r_oc2 = update_jsonc_mcp(oc2, server_name="bethesda-mod-translate", command_argv=["python", "bethesda_translate.py", "mcp", "--stdio"], schema_mode="opencode_auto")
            self.assertTrue(r_oc2["ok"] and r_oc2["schema"] == "opencode_v2", r_oc2)

    def test_set05_backup_and_rollback(self):
        with tempfile.TemporaryDirectory() as td:
            existing = Path(td) / "existing.json"
            existing.write_text('{"keep": true}\n', encoding="utf-8")
            created = Path(td) / "created.json"
            tx = BackupTransaction(Path(td) / "backups", client="codex")
            tx.snapshot_file(existing)
            tx.snapshot_file(created)
            existing.write_text('{"changed": true}\n', encoding="utf-8")
            created.write_text('{"temp": true}\n', encoding="utf-8")
            tx.persist_manifest()

            rb = tx.rollback()
            self.assertTrue(rb["ok"], rb)
            self.assertEqual(existing.read_text(encoding="utf-8"), '{"keep": true}\n')
            self.assertFalse(created.exists())

    def test_set06_09_10_setup_doctor_and_live_mcp_probe(self):
        profiles = load_profiles_json()
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            mods = Path(td) / "Моды с пробелами"
            mods.mkdir(parents=True)
            home.mkdir(parents=True)

            # Dry-run writes nothing
            dry = run_setup(
                REPO_ROOT,
                profiles=profiles,
                agents=["opencode", "codex", "claude-code", "gemini-cli"],
                allowed_roots=[str(mods)],
                dry_run=True,
                verify_stdio=False,
                home=home,
                cwd=Path(td),
                env={"HOME": str(home), "USERPROFILE": str(home)},
            )
            self.assertTrue(dry["ok"], dry)
            self.assertFalse((home / ".codex" / "config.toml").exists())

            # Real setup (skip stdio probe for 3 of 4, run live stdio probe once directly)
            res = run_setup(
                REPO_ROOT,
                profiles=profiles,
                agents=["opencode", "codex", "claude-code", "gemini-cli"],
                allowed_roots=[str(mods)],
                verify_stdio=False,
                home=home,
                cwd=Path(td),
                env={"HOME": str(home), "USERPROFILE": str(home)},
            )
            self.assertTrue(res["ok"], res)
            for cid in ("opencode", "codex", "claude-code", "gemini-cli"):
                self.assertEqual(res["clients"][cid]["status"], "restart_required")

            # Doctor read-only confirms registered & skill ready, client_connected unknown
            doc = run_doctor(
                REPO_ROOT,
                profiles=profiles,
                verify_stdio=False,
                home=home,
                cwd=Path(td),
                env={"HOME": str(home), "USERPROFILE": str(home)},
            )
            self.assertTrue(doc["ok"], doc)
            for cid in ("opencode", "codex", "claude-code", "gemini-cli"):
                self.assertEqual(doc["clients"][cid]["status"], "mcp_registered")
                self.assertEqual(doc["clients"][cid]["client_connected"], "unknown")

            # Real MCP stdio probe
            import sys
            probe = probe_mcp_stdio([sys.executable, str(REPO_ROOT / "bethesda_translate.py"), "mcp", "--stdio", "--allowed-root", str(mods)])
            self.assertTrue(probe["ok"], probe)
            self.assertEqual(probe["status"], "server_verified")
            self.assertEqual(probe["missing_required_tools"], [])
            self.assertTrue(probe["engine_info_ok"])
            self.assertTrue(probe["doctor_ok"])

    def test_fix02_opencode_detects_shared_agents_root_and_upgrades_in_place(self):
        profiles = load_profiles_json()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            cwd = root / "proj"
            cwd.mkdir(parents=True)
            env = {"HOME": str(home), "USERPROFILE": str(home)}
            shared_skill = home / ".agents" / "skills" / "bethesda-mod-translate"
            native_skill = home / ".config" / "opencode" / "skills" / "bethesda-mod-translate"

            # A complete bundle already exists in the shared ~/.agents root
            # (the real-machine layout this fix reproduces).
            installed = install_skill_bundle(
                REPO_ROOT,
                shared_skill,
                engine_command=["python", str(REPO_ROOT / "bethesda_translate.py")],
            )
            self.assertTrue(installed["ok"], installed)

            det = detect_clients(home=home, cwd=cwd, env=env)
            oc = {c["id"]: c for c in det["clients"]}["opencode"]
            self.assertTrue(oc["skill_installed"])
            self.assertEqual(Path(oc["skill_installed_dir"]), shared_skill)
            self.assertIn(str(shared_skill), oc["skill_installed_dirs"])
            # Default install target stays the native root on a clean machine.
            self.assertEqual(Path(oc["skill_dir"]), native_skill)

            doc = run_doctor(
                REPO_ROOT, profiles=profiles, verify_stdio=False,
                home=home, cwd=cwd, env=env,
            )
            oc_doc = doc["clients"]["opencode"]
            self.assertEqual(oc_doc["skill"]["status"], "ready", oc_doc["skill"])
            self.assertEqual(Path(oc_doc["skill"]["skill_dir"]), shared_skill)
            # No MCP config yet -> skill-only state, not registered.
            self.assertEqual(oc_doc["status"], "skill_installed")

        # Fresh home with only a SKILL.md stub in the shared root: setup must
        # upgrade that copy in place and must not create a native-root duplicate.
        with tempfile.TemporaryDirectory() as td2:
            root2 = Path(td2)
            home2 = root2 / "home"
            cwd2 = root2 / "proj"
            cwd2.mkdir(parents=True)
            env2 = {"HOME": str(home2), "USERPROFILE": str(home2)}
            shared2 = home2 / ".agents" / "skills" / "bethesda-mod-translate"
            shared2.mkdir(parents=True)
            (shared2 / "SKILL.md").write_text("---\nname: bethesda-mod-translate\n---\n", encoding="utf-8")
            native2 = home2 / ".config" / "opencode" / "skills" / "bethesda-mod-translate"

            res = run_setup(
                REPO_ROOT,
                profiles=profiles,
                agents=["opencode"],
                allowed_roots=[str(root2 / "mods")],
                verify_stdio=False,
                home=home2,
                cwd=cwd2,
                env=env2,
            )
            self.assertTrue(res["ok"], res)
            self.assertEqual(Path(res["clients"]["opencode"]["skill_dir"]), shared2)
            self.assertTrue((shared2 / "engine.json").is_file())
            self.assertTrue((shared2 / "references" / "skyrim.md").is_file())
            self.assertFalse(native2.exists(), "setup created a duplicate skill copy")
            cfg = home2 / ".config" / "opencode" / "opencode.json"
            self.assertTrue(cfg.is_file())
            self.assertIn("bethesda", cfg.read_text(encoding="utf-8").lower())

    def test_set11_bdd_statuses(self):
        with tempfile.TemporaryDirectory() as td:
            # missing
            self.assertEqual(check_bdd_status("skyrim", {"bdd_path": str(Path(td) / "none.sqlite"), "bdd_archive": ""})["status"], "missing")
            # archive_available
            arch = Path(td) / "BDD.xml.gz"
            arch.write_bytes(b"gz")
            self.assertEqual(check_bdd_status("skyrim", {"bdd_path": str(Path(td) / "none.sqlite"), "bdd_archive": str(arch)})["status"], "archive_available")
            # corrupted
            bad = Path(td) / "bad.sqlite"
            bad.write_bytes(b"not sqlite")
            self.assertEqual(check_bdd_status("skyrim", {"bdd_path": str(bad), "bdd_archive": ""})["status"], "corrupted")
            # indexing
            idx = Path(td) / "idx.sqlite"
            idx.write_bytes(b"x")
            Path(td, "idx.sqlite.tmp").write_bytes(b"tmp")
            self.assertEqual(check_bdd_status("skyrim", {"bdd_path": str(idx), "bdd_archive": ""})["status"], "indexing")
            # ready + probe matched / no_matches
            good = Path(td) / "good.sqlite"
            conn = sqlite3.connect(str(good))
            conn.execute("CREATE TABLE bdd (grup TEXT, champ TEXT, edid TEXT, orig TEXT, orig_norm TEXT, orig_lower TEXT, trad TEXT)")
            conn.execute("INSERT INTO bdd VALUES ('CLAS','FULL','','Spellsword','Spellsword','spellsword','Воин-маг')")
            conn.commit()
            conn.close()
            st_match = check_bdd_status("oblivion", {"bdd_path": str(good), "bdd_archive": ""}, probe_query="Spellsword")
            self.assertEqual(st_match["status"], "ready")
            self.assertEqual(st_match["probe_status"], "matched")
            st_miss = check_bdd_status("oblivion", {"bdd_path": str(good), "bdd_archive": ""}, probe_query="NoSuchTermXYZ")
            self.assertEqual(st_miss["probe_status"], "no_matches")

        # All 6 real bundled games are at least ready or archive_available
        all_bdds = check_all_bdds(load_profiles_json())
        self.assertEqual(len(all_bdds), 6)
        for gid, info in all_bdds.items():
            self.assertIn(info["status"], ("ready", "archive_available"), (gid, info))


if __name__ == "__main__":
    unittest.main()
