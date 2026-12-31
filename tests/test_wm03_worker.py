"""Tests for WM-03 persistent JSONL worker --stdio (single PID, recovery, clean EOF)."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bethesda_translate.py"


class Wm03WorkerTests(unittest.TestCase):
    def test_persistent_single_pid_roundtrip_recovery_and_clean_eof(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td) / "work_a"
            wd.mkdir()
            xml = Path(td) / "a.xml"
            xml.write_bytes(b"<DocumentElement/>")
            (wd / "manifest.json").write_text(
                json.dumps(
                    {
                        "game": "skyrim",
                        "project_id": "proj_1",
                        "source_xml_sha256": hashlib.sha256(xml.read_bytes()).hexdigest(),
                        "scope": ["dialogue"],
                    }
                ),
                encoding="utf-8",
            )

            proc = subprocess.Popen(
                [sys.executable, str(CLI), "worker", "--stdio"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                cwd=td,  # Verify CWD independence
            )
            assert proc.stdin is not None and proc.stdout is not None

            def _cleanup_proc() -> None:
                # Close pipes and reap the child on every outcome so the test
                # does not leak fds (ResourceWarning: unclosed TextIOWrapper).
                try:
                    if proc.stdin is not None and not proc.stdin.closed:
                        proc.stdin.close()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5.0)
                for pipe in (proc.stdout, proc.stderr):
                    if pipe is not None and not pipe.closed:
                        pipe.close()

            self.addCleanup(_cleanup_proc)

            def send(obj_or_raw: dict | str) -> dict:
                line = obj_or_raw if isinstance(obj_or_raw, str) else json.dumps(obj_or_raw)
                proc.stdin.write(line + "\n")
                proc.stdin.flush()
                return json.loads(proc.stdout.readline())

            r_info = send({"request_id": "1", "method": "engine.info", "params": {"protocol_version": "1.0"}})
            self.assertTrue(r_info["ok"])
            self.assertEqual(r_info["result"]["pid"], proc.pid)

            r_bad_ver = send({"request_id": "2", "method": "engine.info", "params": {"protocol_version": "9.0"}})
            self.assertFalse(r_bad_ver["ok"])
            self.assertEqual(r_bad_ver["error"]["code"], "incompatible_version")

            r_broken = send("{broken-json")
            self.assertFalse(r_broken["ok"])

            r_unk = send({"request_id": "3", "method": "no.such.method", "params": {}})
            self.assertFalse(r_unk["ok"])

            r_ins = send({"request_id": "4", "method": "project.inspect", "params": {"work_dir": str(wd), "xml_path": str(xml)}})
            self.assertTrue(r_ins["ok"])
            self.assertTrue(r_ins["result"]["compatible"])

            r_open = send({"request_id": "5", "method": "project.open", "params": {"work_dir": str(wd), "xml_path": str(xml), "read_only": True}})
            self.assertTrue(r_open["ok"])
            self.assertEqual(r_open["result"]["session"]["project_id"], "proj_1")

            r_prog = send({"request_id": "6", "method": "progress", "params": {}})
            self.assertTrue(r_prog["ok"])

            r_pause = send({"request_id": "7", "method": "session.pause", "params": {}})
            self.assertTrue(r_pause["result"]["paused"])
            r_resume = send({"request_id": "8", "method": "session.resume", "params": {}})
            self.assertFalse(r_resume["result"]["paused"])
            r_cancel = send({"request_id": "9", "method": "session.cancel", "params": {}})
            self.assertTrue(r_cancel["result"]["cancelled"])

            r_close = send({"request_id": "10", "method": "project.close", "params": {}})
            self.assertTrue(r_close["ok"])

            proc.stdin.close()
            rc = proc.wait(timeout=10.0)
            self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
