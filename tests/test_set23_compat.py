"""SET-23: compatibility matrix validity and drift/missing-tool detection.

The checker is read-only: these tests never edit a real client config; all
fixtures live in a temporary HOME/APPDATA.
"""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from translator.game_profiles import load_profiles_json
from translator.setup.compat import (
    MATRIX_PATH,
    check_config_schema,
    evaluate_client,
    evaluate_tool_names,
    load_matrix,
    validate_matrix,
)
from translator.setup.engine import run_setup

REPO_ROOT = Path(__file__).resolve().parents[1]
PROFILES = load_profiles_json()
SERVER = "bethesda-mod-translate"


def _env(home: Path) -> dict[str, str]:
    return {"HOME": str(home), "USERPROFILE": str(home), "APPDATA": str(home / "AppData" / "Roaming")}


class MatrixTests(unittest.TestCase):
    def test_matrix_file_valid_and_covers_nine_clients(self) -> None:
        matrix = load_matrix()
        self.assertEqual(validate_matrix(matrix), [])
        self.assertTrue(MATRIX_PATH.is_file())
        for cid in ("opencode", "codex", "claude-code", "gemini-cli", "antigravity",
                    "qwen-code", "vscode", "copilot-cli", "kiro"):
            self.assertIn(cid, matrix["clients"])

    def test_opencode_tracks_1x_and_2x_separately(self) -> None:
        matrix = load_matrix()
        lines = [v["line"] for v in matrix["clients"]["opencode"]["versions"]]
        self.assertTrue(any(x.startswith("1") for x in lines))
        self.assertTrue(any(x.startswith("2") for x in lines))

    def test_validator_rejects_missing_v2_row(self) -> None:
        bad = load_matrix()
        bad["clients"]["opencode"]["versions"] = [bad["clients"]["opencode"]["versions"][0]]
        problems = validate_matrix(bad)
        self.assertTrue(any("1.x and 2.x" in p for p in problems), problems)


class SchemaDriftTests(unittest.TestCase):
    def test_opencode_changed_mcp_shape_reports_client_version_step(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            cfg = home / ".config" / "opencode" / "opencode.json"
            cfg.parent.mkdir(parents=True)
            # Simulate a future/changed schema: mcp became a list.
            cfg.write_text(json.dumps({"mcp": []}), encoding="utf-8")
            before = hashlib.sha256(cfg.read_bytes()).hexdigest()

            direct = check_config_schema("opencode", cfg)
            self.assertEqual(direct["step"], "config_schema")
            self.assertEqual(direct["status"], "fail")

            report = evaluate_client(
                "opencode", version="2.9.9-drift", home=home, cwd=Path(td), env=_env(home),
            )
            self.assertFalse(report["compatible"])
            self.assertEqual(report["client"], "opencode")
            self.assertEqual(report["version"], "2.9.9-drift")
            self.assertEqual(report["failed_step"], "config_schema")
            self.assertTrue(report["recovery"])
            # Read-only: checker must not mutate the user config.
            self.assertEqual(hashlib.sha256(cfg.read_bytes()).hexdigest(), before)

    def test_vscode_wrong_top_level_key_detected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            cfg = home / "AppData" / "Roaming" / "Code" / "User" / "mcp.json"
            cfg.parent.mkdir(parents=True)
            # Copilot-harness format in the classic VS Code file.
            cfg.write_text(json.dumps({"mcpServers": {SERVER: {"command": "x"}}}), encoding="utf-8")
            res = check_config_schema("vscode", cfg)
            self.assertEqual(res["status"], "fail")
            self.assertIn("servers", res["detail"])

    def test_valid_vscode_servers_schema_passes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "mcp.json"
            cfg.write_text(json.dumps({"servers": {SERVER: {"type": "stdio", "command": "python", "args": ["x"]}}}), encoding="utf-8")
            self.assertEqual(check_config_schema("vscode", cfg)["status"], "pass")


class MissingToolTests(unittest.TestCase):
    def test_tool_list_detects_disappeared_required_tool(self) -> None:
        names = {"bmt_engine_info", "bmt_project_open"}  # most tools missing
        res = evaluate_tool_names(names)
        self.assertEqual(res["step"], "tool_list")
        self.assertEqual(res["status"], "fail")
        self.assertIn("bmt_finalize", res["missing"])

    def test_full_tool_set_passes(self) -> None:
        from translator.setup.probe import REQUIRED_MCP_TOOLS
        self.assertEqual(evaluate_tool_names(set(REQUIRED_MCP_TOOLS))["status"], "pass")
        self.assertEqual(evaluate_tool_names(None)["status"], "skip")

    def test_evaluate_client_attributes_missing_tool_step(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home, cwd, mods = root / "home", root / "proj", root / "mods"
            cwd.mkdir(parents=True)
            mods.mkdir()
            env = _env(home)
            setup = run_setup(
                REPO_ROOT, profiles=PROFILES, agents=["kiro"], allowed_roots=[str(mods)],
                verify_stdio=False, home=home, cwd=cwd, env=env, backup_root=root / "bak",
            )
            self.assertTrue(setup["ok"], setup)

            bad_probe = {"ok": False, "status": "broken", "missing_required_tools": ["bmt_finalize"]}
            report = evaluate_client(
                "kiro", version="1.7.76", home=home, cwd=cwd, env=env, probe=bad_probe,
            )
            self.assertEqual(report["failed_step"], "tool_list")
            self.assertEqual(report["version"], "1.7.76")
            self.assertFalse(report["compatible"])

            good_probe = {"ok": True, "status": "server_verified", "missing_required_tools": []}
            ok_report = evaluate_client(
                "kiro", version="1.7.76", home=home, cwd=cwd, env=env, probe=good_probe,
            )
            self.assertTrue(ok_report["compatible"], ok_report["failed_step"])
            self.assertIsNone(ok_report["failed_step"])


if __name__ == "__main__":
    unittest.main()
