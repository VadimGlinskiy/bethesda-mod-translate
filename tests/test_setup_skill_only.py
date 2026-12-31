"""Installation with MCP configuration managed by the host."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from translator.game_profiles import load_profiles_json
from translator.setup.engine import run_setup
from translator.setup.registry import CLIENT_REGISTRY


ROOT = Path(__file__).resolve().parents[1]


class SkillOnlyTests(unittest.TestCase):
    def test_fragment_matches_normal_setup_for_every_adapter(self):
        for cid in CLIENT_REGISTRY:
            with self.subTest(client=cid), tempfile.TemporaryDirectory() as td:
                home = Path(td)
                options = dict(profiles=load_profiles_json(), agents=[cid], home=home,
                               cwd=home, env={"APPDATA": str(home / "roaming")},
                               allowed_roots=[str(home / "Мои моды"), str(home / "Work")],
                               backup_root=home / "backup", verify_stdio=False)
                preview = run_setup(ROOT, skill_only=True, dry_run=True, **options)["clients"][cid]
                cfg = Path(preview["config_path"])
                self.assertFalse(cfg.exists())
                self.assertFalse(Path(preview["skill_dir"]).exists())
                self.assertTrue(cfg.is_relative_to(home))
                cfg.parent.mkdir(parents=True, exist_ok=True)
                original = b'// keep comments and other servers\n{"private":"not-for-output"}'
                cfg.write_bytes(original)
                result = run_setup(ROOT, skill_only=True, **options)["clients"][cid]
                self.assertEqual(cfg.read_bytes(), original)
                self.assertEqual(result["status"], "skill_installed")
                self.assertNotIn("not-for-output", json.dumps(result))
                self.assertTrue((Path(result["skill_dir"]) / "SKILL.md").exists())
                self.assertFalse((home / "backup").exists())
                self.assertEqual(preview["mcp_configs"], result["mcp_configs"])
                self.assertEqual(result["mcp_argv"].count("--allowed-root"), 2)
                cfg.unlink()
                self.assertTrue(run_setup(ROOT, **options)["ok"])
                raw = cfg.read_text(encoding="utf-8-sig")
                fragments = result["mcp_configs"]
                if cid == "codex":
                    self.assertEqual(raw.strip(), fragments["toml"].strip())
                elif cid == "opencode":
                    self.assertEqual(json.loads(raw), fragments["v2"])
                    self.assertEqual(fragments["v2"]["mcp"]["servers"], fragments["v1"]["mcp"])
                else:
                    self.assertEqual(json.loads(raw), fragments["json"])

    def test_cli_rejects_conflicting_actions(self):
        for action in ("--remove", "--upgrade", "--repair"):
            result = subprocess.run([sys.executable, str(ROOT / "bethesda_translate.py"),
                                     "setup", "--skill-only", action, "--json", "--dry-run"],
                                    capture_output=True, encoding="utf-8", timeout=15)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(json.loads(result.stdout)["error"]["code"], "invalid_options")
