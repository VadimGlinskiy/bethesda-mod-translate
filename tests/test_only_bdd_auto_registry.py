"""Regression test: --only filter must keep out/_bdd_auto.json and output_registry.json in sync."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bethesda_translate.py"


class TestOnlyBddAutoRegistry(unittest.TestCase):
    def test_only_book_keeps_bdd_auto_and_output_registry_synced(self) -> None:
        with tempfile.TemporaryDirectory(prefix="only_bdd_") as td:
            root = Path(td)
            bdd = root / "bdd.sqlite"
            conn = sqlite3.connect(str(bdd))
            conn.execute(
                "CREATE TABLE bdd (grup TEXT, champ TEXT, edid TEXT, orig TEXT, orig_norm TEXT, orig_lower TEXT, trad TEXT)"
            )
            conn.execute(
                "INSERT INTO bdd VALUES ('BOOK', 'DESC', 'B1', 'Old Book', 'Old Book', 'old book', 'Старая книга')"
            )
            conn.execute(
                "INSERT INTO bdd VALUES ('MISC', 'FULL', 'M1', 'Iron Key', 'Iron Key', 'iron key', 'Железный ключ')"
            )
            conn.commit()
            conn.close()

            xml = root / "mod.xml"
            xml.write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                "<DocumentElement>\n"
                "  <ESP><GRUP>BOOK</GRUP><ID>00000001</ID><EDID>B1</EDID><CHAMP>DESC</CHAMP>"
                "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Old Book</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
                "  <ESP><GRUP>BOOK</GRUP><ID>00000002</ID><EDID>B2</EDID><CHAMP>DESC</CHAMP>"
                "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Fresh chapter text.</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
                "  <ESP><GRUP>MISC</GRUP><ID>00000003</ID><EDID>M1</EDID><CHAMP>FULL</CHAMP>"
                "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Iron Key</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
                "</DocumentElement>\n",
                encoding="utf-8",
            )
            work = root / "work"
            env = os.environ.copy()
            env["PYTHONUTF8"] = "1"
            env["BDD_SOURCE"] = str(bdd)
            proc = subprocess.run(
                [sys.executable, str(CLI), "--game", "fallout4", "start", str(xml), "--work", str(work), "--only", "book"],
                capture_output=True, text=True, encoding="utf-8", env=env, cwd=str(ROOT),
            )
            self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")

            bdd_auto = json.loads((work / "out" / "_bdd_auto.json").read_text(encoding="utf-8"))
            reg = json.loads((work / "output_registry.json").read_text(encoding="utf-8"))
            mf = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
            expected = reg["outputs"]["out/_bdd_auto.json"]["expected_indices"]
            actual = sorted(int(k) for k in bdd_auto.keys())
            self.assertEqual(actual, [0], f"expected only BOOK idx 0, got {actual}")
            self.assertEqual(expected, actual, f"registry out of sync: expected={expected} actual={actual}")
            self.assertEqual(mf["bdd_auto"], len(bdd_auto))


if __name__ == "__main__":
    unittest.main()
