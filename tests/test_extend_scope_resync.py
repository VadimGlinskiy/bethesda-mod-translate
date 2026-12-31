"""Regression tests for _resync_extended_scope_outputs on --extend-scope."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from translator.eet_tool_impl import _resync_extended_scope_outputs


class TestExtendScopeResync(unittest.TestCase):
    def test_rebuckets_misaligned_out_json_without_data_loss(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            (wd / "out").mkdir(parents=True)
            (wd / "state").mkdir(parents=True)
            # Old misaligned out/*.json
            (wd / "out" / "ent_01.json").write_text(json.dumps({"1": "Один", "2": "Два"}, ensure_ascii=False), encoding="utf-8")
            (wd / "out" / "ent_02.json").write_text(json.dumps({"3": "Три"}, ensure_ascii=False), encoding="utf-8")
            (wd / "out" / "status_fixes.json").write_text(json.dumps({"99": "*"}, ensure_ascii=False), encoding="utf-8")

            con = sqlite3.connect(str(wd / "state" / "project.sqlite"))
            con.execute(
                "CREATE TABLE records (idx INTEGER PRIMARY KEY, chunk TEXT, output_rel TEXT, status TEXT, translation TEXT)"
            )
            con.executemany(
                "INSERT INTO records (idx, chunk, output_rel, status, translation) VALUES (?,?,?,?,?)",
                [
                    (1, "ent_01", "out/ent_01.json", "validated", "Один"),
                    (2, "ent_01", "out/ent_01.json", "validated", "Два"),
                    (3, "ent_02", "out/ent_02.json", "validated", "Три"),
                    (99, "status_fixes", "out/status_fixes.json", "validated", "*"),
                ],
            )
            con.commit()
            con.close()

            # New registry shifts idx 2 from ent_01 -> ent_02 and adds dial_01
            new_registry = {
                "outputs": {
                    "out/ent_01.json": {"chunk": "ent_01", "expected_indices": [1]},
                    "out/ent_02.json": {"chunk": "ent_02", "expected_indices": [2, 3]},
                    "out/dial_01.json": {"chunk": "dial_01", "expected_indices": [10]},
                }
            }
            stats = _resync_extended_scope_outputs(wd, new_registry)
            self.assertEqual(stats, {"files": 2, "records": 3, "skipped_status_fixes": 1})

            e1 = json.loads((wd / "out" / "ent_01.json").read_text(encoding="utf-8"))
            e2 = json.loads((wd / "out" / "ent_02.json").read_text(encoding="utf-8"))
            sf = json.loads((wd / "out" / "status_fixes.json").read_text(encoding="utf-8"))
            self.assertEqual(e1, {"1": "Один"})
            self.assertEqual(e2, {"2": "Два", "3": "Три"})
            self.assertEqual(sf, {"99": "*"})

            con = sqlite3.connect(str(wd / "state" / "project.sqlite"))
            row2 = con.execute("SELECT chunk, output_rel FROM records WHERE idx = 2").fetchone()
            con.close()
            self.assertEqual(row2, ("ent_02", "out/ent_02.json"))


if __name__ == "__main__":
    unittest.main()
