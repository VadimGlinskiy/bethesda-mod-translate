"""Tests for top-6 MCP tools and batched glossary/BDD lookup."""
from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from translator.game_profiles import load_profiles_json
from translator.mcp_server import McpStdioServer


def _rpc(srv: McpStdioServer, out: io.StringIO, msg_id: int, method: str, params: dict) -> dict:
    before = out.tell()
    srv.handle_line(json.dumps({"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params}))
    out.seek(before)
    res = json.loads(out.read().strip())
    out.seek(0, io.SEEK_END)
    return res


def _call_json(srv: McpStdioServer, out: io.StringIO, msg_id: int, name: str, args: dict) -> tuple[bool, dict]:
    r = _rpc(srv, out, msg_id, "tools/call", {"name": name, "arguments": args})
    body = json.loads(r["result"]["content"][0]["text"])
    return bool(r["result"]["isError"]), body


class TestMcpTop6(unittest.TestCase):
    def test_tools_list_and_batch_lookup_and_project_start(self) -> None:
        out = io.StringIO()
        srv = McpStdioServer(stdin=io.StringIO(), stdout=out, stderr=io.StringIO(), profiles=load_profiles_json())

        tl = _rpc(srv, out, 1, "tools/list", {})
        names = [t["name"] for t in tl["result"]["tools"]]
        self.assertEqual(len(names), 17)
        for expected in (
            "bmt_project_start",
            "bmt_estimate",
            "bmt_update_preview",
            "bmt_review_items",
            "bmt_glossary_review",
            "bmt_verify_output",
        ):
            self.assertIn(expected, names)

        with tempfile.TemporaryDirectory(prefix="mcp_top6_") as td:
            root = Path(td)
            xml = root / "Mini.xml"
            xml.write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                "<DocumentElement>\n"
                "  <ESP><GRUP>BOOK</GRUP><ID>00000001</ID><EDID>B1</EDID><CHAMP>DESC</CHAMP>"
                "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Iron Citadel Manual</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
                "</DocumentElement>\n",
                encoding="utf-8",
            )
            wd = root / "work"

            # bmt_project_start prepares & opens rw with --only book
            is_err, st_body = _call_json(
                srv, out, 2, "bmt_project_start",
                {"game": "fallout4", "work_dir": str(wd), "xml_path": str(xml), "only": ["book"]},
            )
            self.assertFalse(is_err, st_body)
            self.assertEqual(st_body["result"]["session"]["game"], "fallout4")
            self.assertFalse(st_body["result"]["session"]["read_only"])

            # Seed glossary_decisions.json and test batch queries
            (wd / "state" / "glossary_decisions.json").write_text(
                json.dumps([
                    {"term": "Iron Citadel", "ru": "Железная Цитадель"},
                    {"term": "Vault 111", "ru": "Убежище 111"},
                ], ensure_ascii=False),
                encoding="utf-8",
            )
            is_err, gl_body = _call_json(
                srv, out, 3, "bmt_glossary_lookup",
                {"queries": ["citadel", "vault"], "source": "glossary"},
            )
            self.assertFalse(is_err, gl_body)
            self.assertEqual(gl_body["result"]["count"], 2)

            # Empty batch rejected cleanly
            is_err, bad_b = _call_json(srv, out, 4, "bmt_glossary_lookup", {"queries": []})
            self.assertTrue(is_err)
            self.assertEqual(bad_b["error"]["code"], "bad_request")

            # Parameter validation on bmt_review_items & bmt_update_preview
            is_err, bad_rev = _call_json(srv, out, 5, "bmt_review_items", {"action": "import"})
            self.assertTrue(is_err)
            self.assertEqual(bad_rev["error"]["code"], "bad_request")


if __name__ == "__main__":
    unittest.main()
