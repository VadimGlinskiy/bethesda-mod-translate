"""SET-15: repair, safe upgrade (stage/swap/rollback) and removal with shared-skill protection."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from translator.setup.bundle import install_skill_bundle, verify_skill_bundle
from translator.setup.config_editor import update_jsonc_mcp, update_toml_mcp
from translator.setup.lifecycle import run_repair, run_remove, run_upgrade
from translator.setup.registry import get_client_spec

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVER = "bethesda-mod-translate"


def _env(home: Path) -> dict[str, str]:
    return {"HOME": str(home), "USERPROFILE": str(home)}


def _install_client(home: Path, cwd: Path, cid: str, allowed_root: Path) -> Path:
    """Create an installed client state (bundle + MCP config) without touching repo backups."""
    spec = get_client_spec(cid)
    paths = spec.resolve_paths(home=home, cwd=cwd, env=_env(home))
    skill_dir = Path(paths["skill_dir"])
    inst = install_skill_bundle(
        REPO_ROOT, skill_dir, engine_command=["python", str(REPO_ROOT / "bethesda_translate.py")]
    )
    assert inst["ok"], inst
    argv = ["python", str(REPO_ROOT / "bethesda_translate.py"), "mcp", "--stdio", "--allowed-root", str(allowed_root)]
    if spec.config_format == "toml":
        res = update_toml_mcp(paths["config_path"], server_name=spec.server_name, command=argv[0], args=argv[1:])
    else:
        res = update_jsonc_mcp(
            paths["config_path"], server_name=spec.server_name, command_argv=argv, schema_mode=spec.mcp_schema
        )
    assert res["ok"], res
    return skill_dir


class Set15RepairTests(unittest.TestCase):
    def test_repair_restores_bundle_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home, cwd, mods = root / "home", root / "proj", root / "mods"
            cwd.mkdir(parents=True)
            mods.mkdir()
            skill = _install_client(home, cwd, "opencode", mods)
            missing = skill / "references" / "skyrim.md"
            missing.unlink()
            self.assertEqual(verify_skill_bundle(skill)["status"], "incomplete")

            res = run_repair(
                REPO_ROOT, agents=["opencode"], verify_stdio=False,
                home=home, cwd=cwd, env=_env(home), backup_root=root / "bak",
            )
            self.assertTrue(res["ok"], res)
            self.assertEqual(verify_skill_bundle(skill)["status"], "ready")
            self.assertTrue(missing.is_file())

            # Second repair: nothing changed.
            res2 = run_repair(
                REPO_ROOT, agents=["opencode"], verify_stdio=False,
                home=home, cwd=cwd, env=_env(home), backup_root=root / "bak",
            )
            self.assertTrue(res2["ok"], res2)
            actions = {a["action"]: a for a in res2["clients"]["opencode"]["actions"]}
            self.assertFalse(actions["config_dedupe_and_register"]["changed"])
            self.assertEqual(actions["skill_bundle_ok"]["changed"], False)

    def test_repair_dedupes_legacy_entries_and_preserves_allowed_root(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home, cwd, mods = root / "home", root / "proj", root / "mods"
            cwd.mkdir(parents=True)
            mods.mkdir()
            cfg = home / ".config" / "opencode" / "opencode.json"
            cfg.parent.mkdir(parents=True)
            keep_root = str(mods / "keep")
            cfg.write_text(json.dumps({
                "mcp": {
                    "rea": {"type": "local", "command": ["node", "rea.mjs"]},
                    SERVER: {"type": "local", "command": ["python", r"C:\old\bethesda_translate.py", "mcp", "--stdio", "--allowed-root", keep_root]},
                    "bethesda_mod_translate": {"type": "local", "command": ["python", r"C:\old\bethesda_translate.py", "mcp", "--stdio"]},
                }
            }), encoding="utf-8")

            res = run_repair(
                REPO_ROOT, agents=["opencode"], verify_stdio=False,
                home=home, cwd=cwd, env=_env(home), backup_root=root / "bak",
            )
            self.assertTrue(res["ok"], res)
            data = json.loads(cfg.read_text(encoding="utf-8"))
            mcp = data["mcp"]
            self.assertIn("rea", mcp)  # foreign server untouched
            own = [k for k in mcp if "bethesda" in k]
            self.assertEqual(own, [SERVER])  # legacy duplicate merged into one canonical key
            argv = mcp[SERVER]["command"]
            self.assertIn("mcp", argv)
            self.assertIn("--allowed-root", argv)
            self.assertIn(keep_root, argv)  # user root preserved across engine-prefix rewrite


class Set15RemoveTests(unittest.TestCase):
    def test_remove_one_client_keeps_other_and_shared_skill(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home, cwd, mods = root / "home", root / "proj", root / "mods"
            cwd.mkdir(parents=True)
            mods.mkdir()
            oc_skill = _install_client(home, cwd, "opencode", mods)
            cx_skill = _install_client(home, cwd, "codex", mods)
            shared_agents = home / ".agents" / "skills" / SERVER
            self.assertEqual(cx_skill.resolve(), shared_agents.resolve())
            self.assertTrue(oc_skill.is_dir() and shared_agents.is_dir())

            # Remove codex while opencode is still registered: shared .agents copy stays.
            res = run_remove(
                REPO_ROOT, agents=["codex"], home=home, cwd=cwd, env=_env(home), backup_root=root / "bak",
            )
            self.assertTrue(res["ok"], res)
            codex_toml = home / ".codex" / "config.toml"
            self.assertNotIn("bethesda", codex_toml.read_text(encoding="utf-8").lower())
            self.assertTrue(shared_agents.is_dir(), "shared skill must stay while opencode uses it")

            # Remove opencode: its native copy goes; with no clients left the shared copy goes too.
            res2 = run_remove(
                REPO_ROOT, agents=["opencode"], home=home, cwd=cwd, env=_env(home), backup_root=root / "bak",
            )
            self.assertTrue(res2["ok"], res2)
            oc_cfg = json.loads((home / ".config" / "opencode" / "opencode.json").read_text(encoding="utf-8"))
            self.assertNotIn(SERVER, oc_cfg.get("mcp", {}))
            self.assertFalse(oc_skill.exists())
            self.assertFalse(shared_agents.exists())

    def test_remove_never_deletes_unowned_skill_folder(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home, cwd = root / "home", root / "proj"
            cwd.mkdir(parents=True)
            foreign = home / ".claude" / "skills" / SERVER
            foreign.mkdir(parents=True)
            (foreign / "SKILL.md").write_text("---\nname: x\n---\nuser data\n", encoding="utf-8")
            # No engine.json ownership marker.
            res = run_remove(
                REPO_ROOT, agents=["claude-code"], home=home, cwd=cwd, env=_env(home), backup_root=root / "bak",
            )
            self.assertTrue(res["ok"], res)
            self.assertTrue(foreign.is_dir(), "non-installer folder must be preserved")

    def test_remove_dry_run_changes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home, cwd, mods = root / "home", root / "proj", root / "mods"
            cwd.mkdir(parents=True)
            mods.mkdir()
            skill = _install_client(home, cwd, "gemini-cli", mods)
            cfg = home / ".gemini" / "settings.json"
            before = cfg.read_bytes()
            res = run_remove(
                REPO_ROOT, agents=["gemini-cli"], dry_run=True,
                home=home, cwd=cwd, env=_env(home), backup_root=root / "bak",
            )
            self.assertTrue(res["ok"], res)
            self.assertTrue(res["dry_run"])
            self.assertEqual(cfg.read_bytes(), before)
            self.assertTrue(skill.is_dir())


class Set15UpgradeTests(unittest.TestCase):
    def test_upgrade_swaps_and_cleans_stale_stage(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home, cwd, mods = root / "home", root / "proj", root / "mods"
            cwd.mkdir(parents=True)
            mods.mkdir()
            skill = _install_client(home, cwd, "opencode", mods)
            stale = skill.parent / f".{SERVER}.new-deadbeef"
            stale.mkdir(parents=True)
            (stale / "junk").write_text("x", encoding="utf-8")

            res = run_upgrade(
                REPO_ROOT, agents=["opencode"], verify_stdio=False,
                home=home, cwd=cwd, env=_env(home), backup_root=root / "bak",
            )
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["clients"]["opencode"]["status"], "upgraded")
            self.assertEqual(verify_skill_bundle(skill)["status"], "ready")
            self.assertFalse(stale.exists())
            self.assertTrue((skill / "engine.json").is_file())

    def test_upgrade_rolls_back_after_switch_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home, cwd, mods = root / "home", root / "proj", root / "mods"
            cwd.mkdir(parents=True)
            mods.mkdir()
            skill = _install_client(home, cwd, "opencode", mods)
            sentinel = skill / "user_sentinel.txt"
            sentinel.write_text("keep-me", encoding="utf-8")

            def boom(_cid: str) -> None:
                raise RuntimeError("simulated post-switch failure")

            res = run_upgrade(
                REPO_ROOT, agents=["opencode"], verify_stdio=False,
                home=home, cwd=cwd, env=_env(home), backup_root=root / "bak",
                _post_switch_hook=boom,
            )
            self.assertFalse(res["ok"])
            self.assertEqual(res["clients"]["opencode"]["status"], "rolled_back")
            self.assertEqual(verify_skill_bundle(skill)["status"], "ready")
            self.assertTrue(sentinel.is_file())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep-me")

    def test_upgrade_rejects_incomplete_candidate_without_touching_install(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home, cwd, mods = root / "home", root / "proj", root / "mods"
            cwd.mkdir(parents=True)
            mods.mkdir()
            skill = _install_client(home, cwd, "opencode", mods)
            marker = skill / "SKILL.md"
            before = marker.read_bytes()
            bad = root / "candidate"
            bad.mkdir()
            (bad / "SKILL.md").write_text("---\nname: x\n---\n", encoding="utf-8")  # missing bundle files

            res = run_upgrade(
                REPO_ROOT, agents=["opencode"], candidate=str(bad), verify_stdio=False,
                home=home, cwd=cwd, env=_env(home), backup_root=root / "bak",
            )
            self.assertFalse(res["ok"])
            self.assertEqual(res["error"]["code"], "bundle_source_incomplete")
            self.assertEqual(marker.read_bytes(), before)
            self.assertEqual(verify_skill_bundle(skill)["status"], "ready")


if __name__ == "__main__":
    unittest.main()
