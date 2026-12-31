"""Unit tests for translator.setup.paths_registry."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from translator.setup.paths_registry import load_shared_paths, update_shared_paths


class TestPathsRegistry(unittest.TestCase):
    def test_merge_preserves_sibling_keys(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "paths.json"
            self.assertEqual(load_shared_paths(fp), {})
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


if __name__ == "__main__":
    unittest.main()
