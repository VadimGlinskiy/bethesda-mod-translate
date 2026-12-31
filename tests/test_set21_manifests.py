"""Unit tests for SET-21 native plugin manifest generation."""
from __future__ import annotations

import unittest

from translator.setup.manifests import generate_all_manifests


class Set21ManifestTests(unittest.TestCase):
    def test_generate_all_manifests_from_single_command(self):
        cmd = ["bethesda-translate.exe", "mcp", "--stdio", "--allowed-root", r"D:\Mods"]
        out = generate_all_manifests(cmd)
        self.assertEqual(set(out.keys()), {"claude_plugin", "gemini_extension", "opencode_v1", "opencode_v2"})
        self.assertEqual(out["claude_plugin"]["mcpServers"]["bethesda-mod-translate"]["command"], cmd[0])
        self.assertEqual(out["gemini_extension"]["contextFileName"], "SKILL.md")
        self.assertIn("bethesda-mod-translate", out["opencode_v1"]["mcp"])
        self.assertIn("bethesda-mod-translate", out["opencode_v2"]["mcp"]["servers"])


if __name__ == "__main__":
    unittest.main()
