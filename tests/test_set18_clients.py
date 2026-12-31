"""SET-18: adapters for Antigravity, Qwen Code, VS Code, Copilot CLI and Kiro.

Config paths/schemas match the 2026-12-31 official-docs research recorded in
docs/CLIENTS.md. Live client reload/trust checks remain manual (SET-14).
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from translator.game_profiles import load_profiles_json
from translator.setup.engine import run_setup
from translator.setup.lifecycle import run_remove
from translator.setup.registry import CLIENT_REGISTRY, detect_clients, get_client_spec

REPO_ROOT = Path(__file__).resolve().parents[1]
PROFILES = load_profiles_json()
SERVER = "bethesda-mod-translate"

NEW_CLIENTS = ["antigravity", "qwen-code", "vscode", "copilot-cli", "kiro"]


def _env(home: Path) -> dict[str, str]:
    appdata = home / "AppData" / "Roaming"
    return {"HOME": str(home), "USERPROFILE": str(home), "APPDATA": str(appdata)}


class Set18RegistryTests(unittest.TestCase):
    def test_nine_clients_and_aliases(self) -> None:
        self.assertEqual(set(NEW_CLIENTS) - set(CLIENT_REGISTRY), set())
        self.assertGreaterEqual(len(CLIENT_REGISTRY), 9)
        self.assertEqual(get_client_spec("qwen").client_id, "qwen-code")
        self.assertEqual(get_client_spec("copilot").client_id, "copilot-cli")
        self.assertEqual(get_client_spec("code").client_id, "vscode")

    def test_detect_lists_new_clients(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            home.mkdir()
            det = detect_clients(home=home, cwd=Path(td), env=_env(home))
            ids = {c["id"] for c in det["clients"]}
            for cid in NEW_CLIENTS:
                self.assertIn(cid, ids)


class Set18InstallShapeTests(unittest.TestCase):
    def _setup(self, td: str, cid: str):
        root = Path(td)
        home, cwd, mods = root / "home", root / "proj", root / "mods"
        cwd.mkdir(parents=True)
        mods.mkdir()
        res = run_setup(
            REPO_ROOT, profiles=PROFILES, agents=[cid], allowed_roots=[str(mods)],
            verify_stdio=False, home=home, cwd=cwd, env=_env(home), backup_root=root / "bak",
        )
        return root, home, res

    def test_antigravity_qwen_kiro_use_mcpservers(self) -> None:
        expected = {
            "antigravity": (".gemini/config/mcp_config.json",),
            "qwen-code": (".qwen/settings.json",),
            "kiro": (".kiro/settings/mcp.json",),
        }
        for cid, rels in expected.items():
            with self.subTest(cid=cid), tempfile.TemporaryDirectory() as td:
                root, home, res = self._setup(td, cid)
                self.assertTrue(res["ok"], res)
                cfg = home / rels[0]
                self.assertTrue(cfg.is_file(), rels[0])
                data = json.loads(cfg.read_text(encoding="utf-8"))
                entry = data["mcpServers"][SERVER]
                self.assertIn("command", entry)
                self.assertIn("mcp", entry["args"])
                # Bundle installed for that client.
                self.assertTrue(Path(res["clients"][cid]["skill_dir"], "SKILL.md").is_file())

    def test_vscode_uses_servers_map_with_stdio_type(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, home, res = self._setup(td, "vscode")
            self.assertTrue(res["ok"], res)
            cfg = home / "AppData" / "Roaming" / "Code" / "User" / "mcp.json"
            self.assertTrue(cfg.is_file())
            data = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertIn("servers", data)
            self.assertNotIn("mcpServers", data)
            entry = data["servers"][SERVER]
            self.assertEqual(entry["type"], "stdio")
            self.assertIn("args", entry)

    def test_copilot_uses_local_type_and_tools(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, home, res = self._setup(td, "copilot-cli")
            self.assertTrue(res["ok"], res)
            cfg = home / ".copilot" / "mcp-config.json"
            data = json.loads(cfg.read_text(encoding="utf-8"))
            entry = data["mcpServers"][SERVER]
            self.assertEqual(entry["type"], "local")
            self.assertEqual(entry["tools"], ["*"])

    def test_remove_kiro_clears_section(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, home, res = self._setup(td, "kiro")
            self.assertTrue(res["ok"], res)
            cfg = home / ".kiro" / "settings" / "mcp.json"
            self.assertIn(SERVER, json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"])
            rem = run_remove(
                REPO_ROOT, agents=["kiro"], home=home, cwd=root / "proj",
                env=_env(home), backup_root=root / "bak",
            )
            self.assertTrue(rem["ok"], rem)
            self.assertNotIn(SERVER, json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"])


if __name__ == "__main__":
    unittest.main()
