"""Tests for WM-08 compact MCP tools (inline submit response + bounded glossary lookup)."""
from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from translator.mcp_server import McpStdioServer


def _rpc(srv: McpStdioServer, out: io.StringIO, msg_id: int, method: str, params: dict) -> dict:
    before = out.tell()
    srv.handle_line(json.dumps({"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params}))
    out.seek(before)
    res = json.loads(out.read().strip())
    out.seek(0, io.SEEK_END)
    return res


class Wm08McpCompactTests(unittest.TestCase):
    def test_inline_submit_and_bounded_glossary_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wd = root / "work"
            (wd / "state").mkdir(parents=True)
            xml = root / "m.xml"
            xml.write_bytes(b"<DocumentElement/>")
            (wd / "manifest.json").write_text(
                json.dumps(
                    {
                        "game": "fallout4",
                        "project_id": "p_wm08",
                        "source_xml_sha256": hashlib.sha256(xml.read_bytes()).hexdigest(),
                    }
                ),
                encoding="utf-8",
            )
            (wd / "state" / "glossary_decisions.json").write_text(
                json.dumps([
                    {"term": "Iron Citadel", "ru": "Железная Цитадель"},
                    {"term": "Vault 111", "ru": "Убежище 111"},
                ], ensure_ascii=False),
                encoding="utf-8",
            )

            out = io.StringIO()
            srv = McpStdioServer(stdin=io.StringIO(), stdout=out, stderr=io.StringIO())
            open_r = _rpc(srv, out, 1, "tools/call", {"name": "bmt_project_open", "arguments": {"work_dir": str(wd), "xml_path": str(xml), "read_only": False}})
            self.assertFalse(open_r["result"]["isError"])

            # Pointwise glossary lookup returns only matching entry
            gl = _rpc(srv, out, 2, "tools/call", {"name": "bmt_glossary_lookup", "arguments": {"query": "citadel"}})
            self.assertFalse(gl["result"]["isError"])
            gl_data = json.loads(gl["result"]["content"][0]["text"])["result"]
            self.assertEqual(gl_data["total"], 1)
            self.assertEqual(gl_data["matches"][0]["ru"], "Железная Цитадель")

            # Inline response dict submit without requiring caller to write a temp file
            with patch.object(srv.worker, "_invoke_cli", return_value={"returncode": 0, "data": {"accepted": True}}):
                sub = _rpc(srv, out, 3, "tools/call", {
                    "name": "bmt_task_submit",
                    "arguments": {
                        "task_id": "dial_01_t0001",
                        "op_id": "op-inline-1",
                        "next": True,
                        "response": {"translations": {"0": "Железная Цитадель"}},
                    },
                })
                self.assertFalse(sub["result"]["isError"])
                sub_body = json.loads(sub["result"]["content"][0]["text"])
                self.assertTrue(sub_body["ok"])
                self.assertEqual(sub_body["result"]["op_id"], "op-inline-1")


if __name__ == "__main__":
    unittest.main()
