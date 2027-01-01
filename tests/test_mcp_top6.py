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
        self.assertEqual(len(names), 25)
        for expected in (
            "bmt_project_start",
            "bmt_estimate",
            "bmt_update_preview",
            "bmt_review_items",
            "bmt_glossary_review",
            "bmt_verify_output",
            "bmt_plugin_update",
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
            srv.allowed_roots = [root.resolve()]
            self.assertIsNotNone(srv._check_paths_allowed({"new_work_dir": str(root.parent / "outside-work")}))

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

            # Regression: bmt_review_items(export) must NOT overwrite source reports/review.jsonl
            rev_log = wd / "reports" / "review.jsonl"
            rev_log.parent.mkdir(parents=True, exist_ok=True)
            seed_line = json.dumps({"idx": 0, "status": "review", "reason": "book_no_safe_boundary"}, ensure_ascii=False)
            rev_log.write_text(seed_line + "\n", encoding="utf-8")
            for call_id in (6, 7):
                is_err, exp_body = _call_json(srv, out, call_id, "bmt_review_items", {"action": "export"})
                self.assertFalse(is_err, exp_body)
                self.assertEqual(exp_body["result"]["total"], 1, exp_body)
                self.assertEqual(len(exp_body["result"]["items"]), 1, exp_body)
                self.assertTrue(str(exp_body["result"]["file_path"]).endswith("review_export.jsonl"))
                self.assertEqual(rev_log.read_text(encoding="utf-8").strip(), seed_line)

            # Explicitly targeting source reports/review.jsonl must be refused without truncating it
            is_err, bad_out = _call_json(
                srv, out, 8, "bmt_review_items", {"action": "export", "file_path": str(rev_log)}
            )
            self.assertTrue(is_err, bad_out)
            self.assertEqual(rev_log.read_text(encoding="utf-8").strip(), seed_line)


if __name__ == "__main__":
    unittest.main()
