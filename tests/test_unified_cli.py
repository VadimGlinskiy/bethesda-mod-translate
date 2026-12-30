"""Smoke tests for the unified bethesda-mod-translate CLI & skill."""
from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bethesda_translate.py"
PROFILES = ROOT / "games" / "profiles.json"


class UnifiedCliTests(unittest.TestCase):
    def test_list_games_reports_all_six_ready(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(CLI), "--list-games"],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        games = {g["game"]: g for g in data["games"]}
        self.assertEqual(
            set(games.keys()),
            {"skyrim", "fallout4", "fallout3", "vegas", "oblivion", "morrowind"},
        )
        for gid, meta in games.items():
            self.assertEqual(meta["engine_mode"], "unified-in-process", f"unexpected mode for {gid}")
            self.assertTrue(meta["bdd_exists"], f"missing bdd.sqlite for {gid}")

    def test_all_references_and_aliases_resolve(self) -> None:
        cfg = json.loads(PROFILES.read_text(encoding="utf-8"))
        for gid, meta in cfg["games"].items():
            ref = ROOT / meta["reference"]
            self.assertTrue(ref.is_file(), f"missing reference card: {ref}")
            alias = meta["aliases"][0]
            proc = subprocess.run(
                [sys.executable, str(CLI), "--game", alias, "--info"],
                capture_output=True,
                text=True,
                check=True,
            )
            info = json.loads(proc.stdout)
            self.assertEqual(info["game"], gid)
            self.assertTrue(info["bdd_exists"])

    def test_help_dispatch_works_for_every_game(self) -> None:
        for gid in ("skyrim", "fallout4", "fallout3", "vegas", "oblivion", "morrowind"):
            proc = subprocess.run(
                [sys.executable, str(CLI), "--game", gid, "--help"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"--help failed for {gid}: {proc.stderr}")
            self.assertIn("start", proc.stdout)


if __name__ == "__main__":
    unittest.main()
