"""Regression tests for CORE-02 (cmd_start mismatch) and CORE-06 (cmd_finalize dry-run validation)."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bethesda_translate.py"

EET4_TEMPLATE = """<?xml version="1.0" encoding="utf-8"?>
<DocumentElement>
  <ESP>
    <EDID>TestSword</EDID>
    <ID>00012345</ID>
    <GRUP>WEAP</GRUP>
    <CHAMP>FULL</CHAMP>
    <ORIGINAL>{original}</ORIGINAL>
    <TRADUIT>{original}</TRADUIT>
    <STATUS>0</STATUS>
    <INDEX>0</INDEX>
  </ESP>
</DocumentElement>
"""


def _snapshot_tree(root: Path) -> dict[str, tuple[str, int]]:
    snap: dict[str, tuple[str, int]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            rel = str(p.relative_to(root))
            data = p.read_bytes()
            snap[rel] = (hashlib.sha256(data).hexdigest(), len(data))
    return snap


def _run_cli(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    process_env = os.environ.copy()
    if env:
        process_env.update(env)
    return subprocess.run(
        [sys.executable, str(CLI), "--game", "skyrim", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        env=process_env,
    )


class Core02And06Tests(unittest.TestCase):
    def test_xml_start_and_finalize_work_without_plugin_core(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            xml_path = tmp_path / "mod.xml"
            work_dir = tmp_path / "work"
            out_xml = tmp_path / "translated.xml"
            xml_path.write_text(EET4_TEMPLATE.format(original="Translated XML Item"), encoding="utf-8")
            env = {"BETHESDA_PLUGIN_CORE_EXE": str(tmp_path / "missing-bethesda-plugin-core.exe")}

            prep = _run_cli("start", str(xml_path), "--work", str(work_dir), env=env)
            self.assertEqual(prep.returncode, 0, f"XML start failed without core:\n{prep.stdout}\n{prep.stderr}")
            finalize = _run_cli(
                "finalize", str(xml_path), "--work", str(work_dir), "--output", str(out_xml), env=env
            )
            self.assertEqual(
                finalize.returncode,
                0,
                f"XML finalize failed without core:\n{finalize.stdout}\n{finalize.stderr}",
            )
            self.assertTrue(out_xml.is_file())
            self.assertIn("Translated XML Item", out_xml.read_text(encoding="utf-8"))

    def test_start_rejects_mismatched_mod_without_modifying_work(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            xml_a = tmp_path / "A.xml"
            xml_a_copy = tmp_path / "A_copy.xml"
            xml_b = tmp_path / "B.xml"
            work_dir = tmp_path / "work"

            content_a = EET4_TEMPLATE.format(original="Iron Blade of Alpha")
            content_b = EET4_TEMPLATE.format(original="Silver Axe of Beta")
            xml_a.write_text(content_a, encoding="utf-8")
            xml_a_copy.write_text(content_a, encoding="utf-8")
            xml_b.write_text(content_b, encoding="utf-8")

            prep = _run_cli("start", str(xml_a), "--work", str(work_dir))
            self.assertEqual(prep.returncode, 0, f"start A failed:\nSTDOUT:\n{prep.stdout}\nSTDERR:\n{prep.stderr}")
            before = _snapshot_tree(work_dir)

            # Different XML content against existing work dir -> exit 6, no mutation.
            mismatch = _run_cli("start", str(xml_b), "--work", str(work_dir))
            self.assertEqual(
                mismatch.returncode,
                6,
                f"expected exit code 6, got {mismatch.returncode}\nSTDOUT:\n{mismatch.stdout}\nSTDERR:\n{mismatch.stderr}",
            )
            payload = json.loads(mismatch.stdout)
            self.assertFalse(payload.get("ok"))
            self.assertIn("update-preview", payload.get("error", ""))
            self.assertEqual(before, _snapshot_tree(work_dir))

            # Identical XML content at a different path -> allowed to resume.
            resume = _run_cli("start", str(xml_a_copy), "--work", str(work_dir))
            self.assertEqual(resume.returncode, 0, f"resume A_copy failed:\nSTDOUT:\n{resume.stdout}\nSTDERR:\n{resume.stderr}")
            res_payload = json.loads(resume.stdout)
            self.assertTrue(res_payload.get("ok"))
            self.assertEqual(res_payload.get("action"), "resume")

    def test_finalize_dry_run_rejects_mismatched_mod_without_writing_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            xml_a = tmp_path / "A.xml"
            xml_b = tmp_path / "B.xml"
            work_dir = tmp_path / "work"
            out_xml = tmp_path / "out.xml"

            xml_a.write_text(EET4_TEMPLATE.format(original="Iron Blade of Alpha"), encoding="utf-8")
            xml_b.write_text(EET4_TEMPLATE.format(original="Silver Axe of Beta"), encoding="utf-8")

            prep = _run_cli("start", str(xml_a), "--work", str(work_dir))
            self.assertEqual(prep.returncode, 0, f"start A failed:\nSTDOUT:\n{prep.stdout}\nSTDERR:\n{prep.stderr}")
            before = _snapshot_tree(work_dir)

            fin = _run_cli("finalize", str(xml_b), "--work", str(work_dir), "--output", str(out_xml), "--dry-run")
            self.assertEqual(
                fin.returncode,
                6,
                f"expected exit code 6, got {fin.returncode}\nSTDOUT:\n{fin.stdout}\nSTDERR:\n{fin.stderr}",
            )
            payload = json.loads(fin.stdout)
            self.assertFalse(payload.get("ok"))
            self.assertNotIn("glossary_sync", payload.get("steps", {}))
            self.assertFalse(out_xml.exists())
            self.assertEqual(before, _snapshot_tree(work_dir))


if __name__ == "__main__":
    unittest.main()
