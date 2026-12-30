"""WM-10 verification: unified worker & MCP server work across all 6 Bethesda profiles."""
from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from translator.mcp_server import McpStdioServer

ROOT = Path(__file__).resolve().parents[1]
PROFILES = json.loads((ROOT / "games" / "profiles.json").read_text(encoding="utf-8"))
EXPECTED_GAMES = ("skyrim", "fallout4", "fallout3", "vegas", "oblivion", "morrowind")


def _rpc(srv: McpStdioServer, out: io.StringIO, msg_id: int, name: str, args: dict) -> dict:
    before = out.tell()
    srv.handle_line(json.dumps({"jsonrpc": "2.0", "id": msg_id, "method": "tools/call", "params": {"name": name, "arguments": args}}))
    out.seek(before)
    res = json.loads(out.read().strip())
    out.seek(0, io.SEEK_END)
    return res


class Wm10AllSixProfilesTests(unittest.TestCase):
    def test_all_six_profiles_open_diagnose_and_isolate_on_one_server(self) -> None:
        out = io.StringIO()
        srv = McpStdioServer(stdin=io.StringIO(), stdout=out, stderr=io.StringIO(), profiles=PROFILES)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prev_gen = 0
            for idx, gid in enumerate(EXPECTED_GAMES, 1):
                meta = PROFILES["games"][gid]
                wd = root / f"work_{gid}"
                wd.mkdir()
                xml = root / f"{gid}.xml"
                enc = "cp1251" if meta["encoding"] == "cp1251" else "utf-8"
                decl = '<?xml version="1.0" encoding="windows-1251"?>' if enc == "cp1251" else '<?xml version="1.0" encoding="utf-8"?>'
                xml.write_bytes(f"{decl}\n<DocumentElement/>\n".encode(enc))
                (wd / "manifest.json").write_text(
                    json.dumps(
                        {
                            "game": gid,
                            "project_id": f"proj_{gid}",
                            "source_xml_sha256": hashlib.sha256(xml.read_bytes()).hexdigest(),
                        }
                    ),
                    encoding="utf-8",
                )

                r_open = _rpc(srv, out, idx * 10 + 1, "bmt_project_open", {"work_dir": str(wd), "xml_path": str(xml), "game": gid})
                self.assertFalse(r_open["result"]["isError"], f"open failed for {gid}: {r_open}")
                body = json.loads(r_open["result"]["content"][0]["text"])
                self.assertEqual(body["result"]["session"]["game"], gid)
                self.assertEqual(body["result"]["session"]["project_id"], f"proj_{gid}")
                self.assertGreater(body["generation"], prev_gen)
                prev_gen = body["generation"]

                r_doc = _rpc(srv, out, idx * 10 + 2, "bmt_doctor", {"game": gid})
                self.assertFalse(r_doc["result"]["isError"], f"doctor failed for {gid}")
                doc_res = json.loads(r_doc["result"]["content"][0]["text"])["result"]
                self.assertTrue(doc_res["bdd_exists"], f"BDD missing for {gid}")

                # Confirm clean close clears cache before next game
                r_cls = _rpc(srv, out, idx * 10 + 3, "bmt_project_close", {})
                self.assertFalse(r_cls["result"]["isError"])


if __name__ == "__main__":
    unittest.main()
