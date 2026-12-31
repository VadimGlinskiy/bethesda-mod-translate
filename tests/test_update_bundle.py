"""Tests for safe bundle update and EXE-only rollback (CORE-07 / A07.12)."""
from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

UPDATE_SCRIPT = Path(__file__).resolve().parent.parent / "packaging" / "update_bundle.ps1"


def _make_bundle(target: Path, *, version: str, game: str = "bethesda", tamper: bool = False) -> None:
    target.mkdir(parents=True, exist_ok=True)
    exe = target / "bethesda-translate.exe"
    exe.write_bytes(f"exe-{version}".encode("utf-8"))
    sha = "0" * 64 if tamper else hashlib.sha256(exe.read_bytes()).hexdigest()
    (target / "version.json").write_text(
        json.dumps({"game": game, "version": version, "files": {"bethesda-translate.exe": sha}}),
        encoding="utf-8",
    )


class TestUpdateBundle(unittest.TestCase):
    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        # Windows PowerShell 5.1 writes localized errors using the OEM/ANSI codepage
        # (cp866/cp1251 on RU hosts), while Python 3.15+ decodes child output as UTF-8
        # in UTF-8 mode. errors="replace" keeps the ASCII markers the assertions need
        # ("SHA-256 mismatch") without a reader-thread UnicodeDecodeError (FIX-01).
        return subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(UPDATE_SCRIPT), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    def test_upgrade_and_rollback_preserve_user_work(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live = root / "bethesda-translate"
            cand = root / "cand_v2"
            user_work = root / "user_work"
            user_work.mkdir()
            (user_work / "project.txt").write_text("keep-me", encoding="utf-8")

            _make_bundle(live, version="1.0.0")
            _make_bundle(cand, version="2.0.0")

            up = self._run("-InstallDir", str(live), "-CandidateDir", str(cand))
            self.assertEqual(up.returncode, 0, up.stderr)
            self.assertEqual(json.loads((live / "version.json").read_text(encoding="utf-8"))["version"], "2.0.0")
            self.assertTrue((root / "bethesda-translate.prev").is_dir())
            self.assertEqual((user_work / "project.txt").read_text(encoding="utf-8"), "keep-me")

            rb = self._run("-InstallDir", str(live), "-Rollback")
            self.assertEqual(rb.returncode, 0, rb.stderr)
            self.assertEqual(json.loads((live / "version.json").read_text(encoding="utf-8"))["version"], "1.0.0")
            self.assertEqual((user_work / "project.txt").read_text(encoding="utf-8"), "keep-me")

    def test_tampered_candidate_rejected_specifically_for_sha256_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live = root / "bethesda-translate"
            bad = root / "cand_bad"
            user_work = root / "user_work"
            user_work.mkdir()
            (user_work / "project.txt").write_text("keep-me", encoding="utf-8")

            _make_bundle(live, version="1.0.0")
            _make_bundle(bad, version="2.0.0", tamper=True)

            res = self._run("-InstallDir", str(live), "-CandidateDir", str(bad))
            self.assertNotEqual(res.returncode, 0)
            combined = f"{res.stdout}\n{res.stderr}"
            self.assertIn("SHA-256 mismatch", combined)
            self.assertEqual(json.loads((live / "version.json").read_text(encoding="utf-8"))["version"], "1.0.0")
            self.assertEqual((user_work / "project.txt").read_text(encoding="utf-8"), "keep-me")


if __name__ == "__main__":
    unittest.main()
