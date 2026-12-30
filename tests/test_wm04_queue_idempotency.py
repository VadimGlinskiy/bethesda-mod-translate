"""Tests for WM-04 logical worker forwarding, idempotent op_id replay, and operation.status."""
from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from translator.worker import WorkerServer


def _call(srv: WorkerServer, out: io.StringIO, req_id: str, method: str, params: dict) -> dict:
    before = out.tell()
    srv.handle_line(json.dumps({"request_id": req_id, "method": method, "params": params}))
    out.seek(before)
    msg = json.loads(out.read().strip())
    out.seek(0, io.SEEK_END)
    return msg


class Wm04QueueIdempotencyTests(unittest.TestCase):
    def test_op_id_idempotent_replay_conflict_and_status_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wd = root / "work"
            wd.mkdir()
            xml = root / "m.xml"
            xml.write_bytes(b"<DocumentElement/>")
            (wd / "manifest.json").write_text(
                json.dumps(
                    {
                        "game": "skyrim",
                        "project_id": "p1",
                        "source_xml_sha256": hashlib.sha256(xml.read_bytes()).hexdigest(),
                        "scope": ["dialogue"],
                    }
                ),
                encoding="utf-8",
            )
            resp_file = root / "ans.json"
            resp_file.write_text('{"translations": {"0": "Привет"}}', encoding="utf-8")

            out = io.StringIO()
            srv = WorkerServer(stdin=io.StringIO(), stdout=out, stderr=io.StringIO())
            self.assertTrue(_call(srv, out, "o1", "project.open", {"work_dir": str(wd), "xml_path": str(xml), "read_only": False})["ok"])

            calls: list[list[str]] = []

            def fake_invoke(args: list[str]) -> dict:
                calls.append(args)
                return {"returncode": 0, "data": {"accepted": True, "next_task_id": "t2"}}

            with patch.object(srv, "_invoke_cli", side_effect=fake_invoke):
                first = _call(
                    srv,
                    out,
                    "s1",
                    "task.submit",
                    {"task_id": "t1", "response_path": str(resp_file), "worker": "w1", "op_id": "op-123", "next": True},
                )
                self.assertTrue(first["ok"])
                self.assertFalse(first["result"]["replayed"])
                self.assertEqual(len(calls), 1)
                self.assertIn("--worker", calls[0])
                self.assertIn("w1", calls[0])

                # Exact replay must NOT re-execute CLI
                replay = _call(
                    srv,
                    out,
                    "s2",
                    "task.submit",
                    {"task_id": "t1", "response_path": str(resp_file), "worker": "w1", "op_id": "op-123", "next": True},
                )
                self.assertTrue(replay["ok"])
                self.assertTrue(replay["result"]["replayed"])
                self.assertEqual(replay["result"]["data"]["next_task_id"], "t2")
                self.assertEqual(len(calls), 1)

                # Same op_id with different payload must return conflict
                resp_file.write_text('{"translations": {"0": "Другое"}}', encoding="utf-8")
                conflict = _call(
                    srv,
                    out,
                    "s3",
                    "task.submit",
                    {"task_id": "t1", "response_path": str(resp_file), "worker": "w1", "op_id": "op-123", "next": True},
                )
                self.assertFalse(conflict["ok"])
                self.assertEqual(conflict["error"]["code"], "conflict")

            # Simulate worker restart: operation.status recovers persisted outcome from disk
            out2 = io.StringIO()
            srv2 = WorkerServer(stdin=io.StringIO(), stdout=out2, stderr=io.StringIO())
            self.assertTrue(_call(srv2, out2, "o2", "project.open", {"work_dir": str(wd), "xml_path": str(xml), "read_only": True})["ok"])
            st = _call(srv2, out2, "st1", "operation.status", {"op_id": "op-123"})
            self.assertTrue(st["ok"])
            self.assertEqual(st["result"]["outcome"]["data"]["next_task_id"], "t2")
            self.assertEqual(st["result"]["worker"], "w1")

            missing = _call(srv2, out2, "st2", "operation.status", {"op_id": "nope"})
            self.assertFalse(missing["ok"])
            self.assertEqual(missing["error"]["code"], "not_found")


if __name__ == "__main__":
    unittest.main()
