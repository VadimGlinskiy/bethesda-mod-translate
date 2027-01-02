"""Unit tests for translator.setup.paths_registry."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from translator.setup.paths_registry import inspect_shared_paths, load_shared_paths, update_shared_paths


class TestPathsRegistry(unittest.TestCase):
    def test_merge_preserves_sibling_keys(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "paths.json"
            self.assertEqual(load_shared_paths(fp), {})
            self.assertEqual(inspect_shared_paths(fp)["status"], "missing")
            update_shared_paths({"modqa_repo": r"D:\Skills\mod-translation-qa"}, path=fp)
            update_shared_paths(
                {
                    "bmt_repo": r"D:\Skills\bethesda-mod-translate",
                    "bmt_work_dir": r"D:\Skills\bethesda-mod-translate\work",
                    "xml_roots": None,
                },
                path=fp,
            )
            data = load_shared_paths(fp)
            self.assertEqual(data["schema_version"], 1)
            self.assertEqual(data["modqa_repo"], r"D:\Skills\mod-translation-qa")
            self.assertEqual(data["bmt_repo"], r"D:\Skills\bethesda-mod-translate")
            self.assertNotIn("xml_roots", data)
            self.assertEqual(inspect_shared_paths(fp)["status"], "ok")
            # Atomic write leaves no leftover .tmp files.
            self.assertEqual(list(Path(td).glob("*.tmp")), [])

    def test_corrupt_paths_json_is_diagnosed_and_not_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "paths.json"
            fp.write_text("{broken json", encoding="utf-8")
            info = inspect_shared_paths(fp)
            self.assertTrue(info["exists"])
            self.assertEqual(info["status"], "corrupted")
            self.assertIn("error", info)
            with self.assertRaises(ValueError):
                update_shared_paths({"bmt_repo": r"D:\BMT"}, path=fp)
            self.assertEqual(fp.read_text(encoding="utf-8"), "{broken json")


if __name__ == "__main__":
    unittest.main()
