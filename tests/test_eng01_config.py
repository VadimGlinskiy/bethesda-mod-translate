"""Configuration precedence, legacy compatibility, six-profile, and interface parity tests."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from translator.game_profiles import build_game_profile, canonicalize_game_id, load_profiles_json
from translator.mcp_server import TOOLS, _TOOL_TO_METHOD
from translator.setup.install_layout import default_data_root, resolve_layout
from translator.setup.probe import REQUIRED_MCP_TOOLS
from translator.setup.paths_registry import inspect_shared_paths, load_shared_paths, update_shared_paths
from translator.worker import WorkerServer

EXPECTED_GAMES = {"skyrim", "fallout4", "fallout3", "vegas", "oblivion", "morrowind"}
EXPECTED_WORKER_ONLY = {"health", "repair.stale_temp", "session.cancel", "session.pause", "session.resume"}


class Eng01ConfigTests(unittest.TestCase):
    def test_all_six_profiles_resolve_canonically(self) -> None:
        cfg = load_profiles_json()
        self.assertEqual(set(cfg["games"].keys()), EXPECTED_GAMES)
        for gid in sorted(EXPECTED_GAMES):
            with self.subTest(game=gid):
                self.assertEqual(canonicalize_game_id(gid, profiles=cfg), gid)
                prof = build_game_profile(gid, profiles=cfg)
                self.assertEqual(prof.game_id, gid)
                self.assertIn(prof.encoding, {"utf-8", "cp1251"})
                self.assertTrue(prof.bdd_path)
                self.assertTrue(prof.bdd_archive)
                self.assertTrue(prof.qa_profile)
                for alias in prof.aliases:
                    self.assertEqual(canonicalize_game_id(alias, profiles=cfg), gid)

    def test_bdd_source_precedence(self) -> None:
        cfg = load_profiles_json()
        default_prof = build_game_profile("oblivion", profiles=cfg)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BDD_SOURCE", None)
            self.assertEqual(build_game_profile("oblivion", profiles=cfg).bdd_path, default_prof.bdd_path)
            os.environ["BDD_SOURCE"] = r"D:\Override\env.sqlite"
            self.assertEqual(build_game_profile("oblivion", profiles=cfg).bdd_path, r"D:\Override\env.sqlite")
            self.assertEqual(
                build_game_profile("oblivion", profiles=cfg, bdd_override=r"D:\Override\arg.sqlite").bdd_path,
                r"D:\Override\arg.sqlite",
            )

    def test_data_root_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            local = Path(td) / "local"
            custom = Path(td) / "custom"
            explicit = Path(td) / "explicit"
            self.assertEqual(default_data_root(repo_root=repo, env={}, frozen=False), repo.resolve())
            self.assertEqual(
                default_data_root(repo_root=repo, env={"LOCALAPPDATA": str(local)}, frozen=True),
                local / "BethesdaModTranslate",
            )
            self.assertEqual(
                default_data_root(repo_root=repo, env={"LOCALAPPDATA": str(local), "BMT_INSTALLED": "1"}),
                local / "BethesdaModTranslate",
            )
            self.assertEqual(
                default_data_root(
                    repo_root=repo,
                    env={"LOCALAPPDATA": str(local), "BMT_DATA_DIR": str(custom)},
                    frozen=True,
                ),
                custom,
            )
            layout = resolve_layout(
                repo_root=repo,
                data_root=explicit,
                env={"BMT_DATA_DIR": str(custom)},
                frozen=True,
            )
            self.assertEqual(layout.data_root, explicit.resolve())
            self.assertEqual(layout.work_root, explicit.resolve() / "work")

    def test_shared_paths_preserves_unknown_keys_and_accepts_legacy_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "paths.json"
            fp.write_text(
                json.dumps({"modqa_repo": r"D:\QA", "custom_future_key": {"nested": True}}),
                encoding="utf-8",
            )
            # Legacy file without schema_version or optional keys loads cleanly.
            info = inspect_shared_paths(fp)
            self.assertTrue(info["exists"])
            self.assertNotIn("xml_roots", info["entries"])
            self.assertFalse(info["modqa_desktop_exists"])

            update_shared_paths({"bmt_repo": r"D:\BMT", "xml_roots": None}, path=fp)
            loaded = load_shared_paths(fp)
            self.assertEqual(loaded["schema_version"], 1)
            self.assertEqual(loaded["modqa_repo"], r"D:\QA")
            self.assertEqual(loaded["bmt_repo"], r"D:\BMT")
            self.assertEqual(loaded["custom_future_key"], {"nested": True})
            self.assertNotIn("xml_roots", loaded)

    def test_worker_mcp_and_probe_parity(self) -> None:
        tool_names = [t["name"] for t in TOOLS]
        self.assertEqual(len(tool_names), len(set(tool_names)))
        self.assertEqual(set(tool_names), set(_TOOL_TO_METHOD.keys()))

        worker = WorkerServer()
        worker_methods = set(worker._handlers.keys())
        mcp_methods = set(_TOOL_TO_METHOD.values())

        self.assertEqual(mcp_methods - worker_methods, set())
        self.assertEqual(worker_methods - mcp_methods, EXPECTED_WORKER_ONLY)
        self.assertEqual(REQUIRED_MCP_TOOLS - set(tool_names), set())


if __name__ == "__main__":
    unittest.main()
