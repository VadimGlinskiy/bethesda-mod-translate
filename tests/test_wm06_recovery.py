"""Tests for WM-06 diagnostics vs explicit repair and safe finalize preservation."""
from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from translator.worker import WorkerServer


def _call(srv: WorkerServer, out: io.StringIO, req_id: str, method: str, params: dict) -> dict:
    before = out.tell()
    srv.handle_line(json.dumps({"request_id": req_id, "method": method, "params": params}))
    out.seek(before)
    msg = json.loads(out.read().strip())
    out.seek(0, io.SEEK_END)
    return msg


class Wm06RecoveryTests(unittest.TestCase):
    def test_doctor_is_read_only_and_repair_removes_only_stale_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wd = root / "work"
            (wd / "state").mkdir(parents=True)
            (wd / "out").mkdir(parents=True)
            xml = root / "m.xml"
            xml.write_bytes(b"<DocumentElement/>")
            (wd / "manifest.json").write_text(
                json.dumps(
                    {
                        "game": "skyrim",
                        "project_id": "p1",
                        "source_xml_sha256": hashlib.sha256(xml.read_bytes()).hexdigest(),
                    }
                ),
                encoding="utf-8",
            )
            good_out = wd / "out" / "dial_01.json"
            good_out.write_text('{"0": "Привет"}', encoding="utf-8")
            stale_tmp = wd / "state" / "worker_ops.json.tmp"
            stale_tmp.write_text("{partial", encoding="utf-8")

            out = io.StringIO()
            srv = WorkerServer(stdin=io.StringIO(), stdout=out, stderr=io.StringIO())
            _call(srv, out, "o1", "project.open", {"work_dir": str(wd), "xml_path": str(xml), "read_only": False})

            # Diagnostic doctor must report stale temp WITHOUT deleting it
            doc = _call(srv, out, "d1", "doctor", {})
            self.assertTrue(doc["ok"])
            self.assertIn("state/worker_ops.json.tmp", doc["result"]["stale_tmp_files"])
            self.assertTrue(stale_tmp.is_file())
            self.assertIn("source_of_truth", doc["result"])
            # FIX-03: SQLite worker_ops table is authoritative after BMT-09;
            # the legacy JSON ledger must not be advertised as the source of truth.
            sot = doc["result"]["source_of_truth"]
            self.assertIn("project.sqlite#worker_ops", sot["worker_operations"])
            self.assertNotEqual(sot["worker_operations"], "state/worker_ops.json")
            self.assertIn("legacy", sot["worker_operations_legacy"])

            # Dry-run repair leaves tmp intact
            r_dry = _call(srv, out, "r1", "repair.stale_temp", {"dry_run": True})
            self.assertTrue(r_dry["ok"])
            self.assertEqual(r_dry["result"]["count"], 1)
            self.assertTrue(stale_tmp.is_file())

            # Real repair removes ONLY *.tmp and leaves confirmed files untouched
            r_real = _call(srv, out, "r2", "repair.stale_temp", {"dry_run": False})
            self.assertTrue(r_real["ok"])
            self.assertFalse(stale_tmp.exists())
            self.assertEqual(good_out.read_text(encoding="utf-8"), '{"0": "Привет"}')


if __name__ == "__main__":
    unittest.main()
