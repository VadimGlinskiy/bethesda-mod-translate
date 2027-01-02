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
    def test_mcp_resume_opens_exact_project_and_returns_diagnostics(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mcp_resume_") as temporary:
            root = Path(temporary).resolve()
            source = root / "Example.xml"
            source.write_text(
                '<DocumentElement><ESP><GRUP>INFO</GRUP><ID>00000001</ID><EDID>DialA</EDID>'
                '<CHAMP>NAM1</CHAMP><INDEX>0</INDEX><STATUS>0</STATUS>'
                '<ORIGINAL>Hello, friend.</ORIGINAL><TRADUIT></TRADUIT></ESP></DocumentElement>',
                encoding="utf-8",
            )
            work_root = root / "work"
            work = work_root / "Example"
            out = io.StringIO()
            srv = McpStdioServer(stdin=io.StringIO(), stdout=out, stderr=io.StringIO(), profiles=load_profiles_json())
            srv.allowed_roots = [root]
            is_err, started = _call_json(
                srv,
                out,
                1,
                "bmt_project_start",
                {"game": "fallout4", "work_dir": str(work), "xml_path": str(source), "only": ["dialogue"]},
            )
            self.assertFalse(is_err, started)
            _call_json(srv, out, 2, "bmt_project_close", {})

            reply = _rpc(
                srv,
                out,
                3,
                "tools/call",
                {"name": "bmt_resume", "arguments": {
                    "game": "fallout4",
                    "source_path": str(source),
                    "source_kind": "xml",
                    "work_root": str(work_root),
                    "only": ["dialogue"],
                }},
            )
            self.assertNotIn("error", reply, reply)
            is_err = reply["result"]["isError"]
            resumed = json.loads(reply["result"]["content"][0]["text"])
            self.assertFalse(is_err, resumed)
            result = resumed["result"]
            self.assertEqual(result["status"], "resumed")
            self.assertEqual(result["discovery"]["status"], "resume_project")
            self.assertEqual(result["project"]["session"]["work_dir"], str(work))
            self.assertFalse(result["project"]["session"]["read_only"])
            self.assertEqual(result["doctor"]["game"], "fallout4")
            self.assertEqual(result["progress"]["scope"]["effective"], ["dialogue"])

    def test_mcp_resume_never_opens_non_exact_discovery_results(self) -> None:
        for status in ("ambiguous", "not_found"):
            with self.subTest(status=status):
                out = io.StringIO()
                srv = McpStdioServer(stdin=io.StringIO(), stdout=out, stderr=io.StringIO(), profiles=load_profiles_json())
                calls: list[str] = []

                def discover_only(method: str, _params: dict) -> dict:
                    calls.append(method)
                    return {
                        "request_id": "mcp",
                        "ok": True,
                        "session_id": "resume-test",
                        "generation": 0,
                        "result": {"status": status, "candidates": []},
                    }

                srv._call_worker = discover_only  # type: ignore[method-assign]
                is_err, body = _call_json(
                    srv,
                    out,
                    1,
                    "bmt_resume",
                    {"game": "fallout4", "source_path": "source.xml", "source_kind": "xml"},
                )

                self.assertFalse(is_err, body)
                self.assertEqual(body["result"]["status"], status)
                self.assertFalse(body["result"]["opened"])
                self.assertEqual(calls, ["project.discover"])

    def test_mcp_resume_applies_allowed_root_guard(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mcp_resume_guard_") as temporary:
            root = Path(temporary).resolve()
            allowed = root / "allowed"
            outside = root / "outside" / "Example.xml"
            allowed.mkdir()
            outside.parent.mkdir()
            out = io.StringIO()
            srv = McpStdioServer(stdin=io.StringIO(), stdout=out, stderr=io.StringIO(), profiles=load_profiles_json())
            srv.allowed_roots = [allowed]

            is_err, body = _call_json(
                srv,
                out,
                1,
                "bmt_resume",
                {
                    "game": "fallout4",
                    "source_path": str(outside),
                    "source_kind": "xml",
                    "work_root": str(allowed),
                },
            )

            self.assertTrue(is_err, body)
            self.assertIn("forbidden_path", body["error"]["code"])

    def test_mcp_resume_checks_discovered_project_against_allowed_roots(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mcp_resume_discovered_guard_") as temporary:
            root = Path(temporary).resolve()
            allowed = root / "allowed"
            outside_work = root / "outside" / "Example"
            allowed.mkdir()
            outside_work.parent.mkdir()
            source = allowed / "Example.xml"
            source.write_text("<DocumentElement/>", encoding="utf-8")
            out = io.StringIO()
            srv = McpStdioServer(stdin=io.StringIO(), stdout=out, stderr=io.StringIO(), profiles=load_profiles_json())
            srv.allowed_roots = [allowed]
            calls: list[str] = []

            def discover_outside_work(method: str, _params: dict) -> dict:
                calls.append(method)
                return {
                    "request_id": "mcp",
                    "ok": True,
                    "session_id": "resume-test",
                    "generation": 0,
                    "result": {"status": "resume_project", "resume_work_dir": str(outside_work)},
                }

            srv._call_worker = discover_outside_work  # type: ignore[method-assign]
            is_err, body = _call_json(
                srv,
                out,
                1,
                "bmt_resume",
                {
                    "game": "fallout4",
                    "source_path": str(source),
                    "source_kind": "xml",
                    "work_root": str(allowed),
                },
            )

            self.assertTrue(is_err, body)
            self.assertEqual(body["error"]["code"], "forbidden_path")
            self.assertEqual(calls, ["project.discover"])

    def test_mcp_resume_checks_default_work_root_before_discovery(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mcp_resume_default_root_guard_") as temporary:
            root = Path(temporary).resolve()
            allowed = root / "allowed"
            allowed.mkdir()
            source = allowed / "Example.xml"
            source.write_text("<DocumentElement/>", encoding="utf-8")
            out = io.StringIO()
            srv = McpStdioServer(stdin=io.StringIO(), stdout=out, stderr=io.StringIO(), profiles=load_profiles_json())
            srv.allowed_roots = [allowed]
            calls: list[str] = []

            def discover_if_called(method: str, _params: dict) -> dict:
                calls.append(method)
                return {
                    "request_id": "mcp",
                    "ok": True,
                    "session_id": "resume-test",
                    "generation": 0,
                    "result": {"status": "not_found"},
                }

            srv._call_worker = discover_if_called  # type: ignore[method-assign]
            is_err, body = _call_json(
                srv,
                out,
                1,
                "bmt_resume",
                {"game": "fallout4", "source_path": str(source), "source_kind": "xml"},
            )

            self.assertTrue(is_err, body)
            self.assertEqual(body["error"]["code"], "forbidden_path")
            self.assertEqual(calls, [])

    def test_mcp_work_discover_selects_highest_numeric_revision(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mcp_work_discover_") as temporary:
            root = Path(temporary).resolve()
            work_root = root / "work"
            work_root.mkdir()
            source = root / "Example_ABCDEF12.xml"
            source.write_text("<DocumentElement />", encoding="utf-8")
            for name in ("Example_11111111", "Example", "Example_v2", "Example_v10"):
                work = work_root / name
                work.mkdir()
                (work / "manifest.json").write_text(json.dumps({
                    "game": "oblivion",
                    "logical_mod_key": "Example",
                    "mod_xml": str(source),
                    "source_xml_sha256": "a" * 64,
                }), encoding="utf-8")

            out = io.StringIO()
            srv = McpStdioServer(stdin=io.StringIO(), stdout=out, stderr=io.StringIO(), profiles=load_profiles_json())
            srv.allowed_roots = [root]
            is_err, result = _call_json(
                srv,
                out,
                1,
                "bmt_work_discover",
                {
                    "game": "oblivion",
                    "source_path": str(source),
                    "source_kind": "xml",
                    "work_root": str(work_root),
                },
            )

            self.assertFalse(is_err, result)
            self.assertEqual(result["result"]["status"], "previous_project")
            self.assertEqual(Path(result["result"]["selected_work_dir"]).name, "Example_v10")

    def test_mcp_update_creates_revision_and_preserves_previous_project(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mcp_update_revision_") as temporary:
            root = Path(temporary).resolve()
            for game in ("fallout4", "skyrim", "oblivion", "morrowind", "fallout3", "vegas"):
                with self.subTest(game=game):
                    game_root = root / game
                    game_root.mkdir()
                    out = io.StringIO()
                    srv = McpStdioServer(stdin=io.StringIO(), stdout=out, stderr=io.StringIO(), profiles=load_profiles_json())
                    srv.allowed_roots = [game_root]
                    old_xml = game_root / "Example_11111111.xml"
                    new_xml = game_root / "Example_22222222.xml"
                    work = game_root / "work" / "Example_11111111"
                    common = (
                        '<ESP><GRUP>MISC</GRUP><EDID>Common</EDID><CHAMP>FULL</CHAMP><INDEX>0</INDEX>'
                        '<ID>00000001</ID><ORIGINAL>Iron Shield</ORIGINAL><TRADUIT>Железный щит</TRADUIT></ESP>'
                    )
                    changed_old = (
                        '<ESP><GRUP>MISC</GRUP><EDID>Changed</EDID><CHAMP>FULL</CHAMP><INDEX>0</INDEX>'
                        '<ID>00000002</ID><ORIGINAL>Old Text</ORIGINAL><TRADUIT>Старый текст</TRADUIT></ESP>'
                    )
                    changed_new = changed_old.replace("Old Text", "New Text").replace("Старый текст", "")
                    added = (
                        '<ESP><GRUP>MISC</GRUP><EDID>Added</EDID><CHAMP>FULL</CHAMP><INDEX>0</INDEX>'
                        '<ID>00000003</ID><ORIGINAL>New Item</ORIGINAL><TRADUIT /></ESP>'
                    )
                    old_xml.write_text("<DocumentElement>" + common + changed_old + "</DocumentElement>", encoding="utf-8")
                    new_xml.write_text("<DocumentElement>" + common.replace("Железный щит", "") + changed_new + added + "</DocumentElement>", encoding="utf-8")

                    is_err, started = _call_json(
                        srv,
                        out,
                        1,
                        "bmt_project_start",
                        {"game": game, "work_dir": str(work), "xml_path": str(old_xml), "only": ["entity"]},
                    )
                    self.assertFalse(is_err, started)
                    old_manifest_bytes = (work / "manifest.json").read_bytes()
                    is_err, preview = _call_json(
                        srv,
                        out,
                        2,
                        "bmt_update_preview",
                        {"game": game, "xml_path": str(new_xml), "previous_work": str(work)},
                    )
                    self.assertFalse(is_err, preview)
                    self.assertEqual(preview["result"]["counts"]["changed"], 1)
                    self.assertEqual(preview["result"]["counts"]["new"], 1)

                    is_err, applied = _call_json(
                        srv,
                        out,
                        3,
                        "bmt_update",
                        {"game": game, "xml_path": str(new_xml), "previous_work": str(work)},
                    )
                    self.assertFalse(is_err, applied)
                    result = applied["result"]
                    self.assertEqual(result["counts"]["carry_over_applied"], 1)
                    self.assertEqual(Path(result["target_work"]).name, "Example")
                    target_manifest = json.loads((Path(result["target_work"]) / "manifest.json").read_text(encoding="utf-8"))
                    self.assertEqual(target_manifest["only_kinds"], ["entity"])
                    self.assertEqual((work / "manifest.json").read_bytes(), old_manifest_bytes)
                    is_err, resumed = _call_json(
                        srv,
                        out,
                        4,
                        "bmt_update",
                        {"game": game, "xml_path": str(new_xml), "previous_work": str(work)},
                    )
                    self.assertFalse(is_err, resumed)
                    self.assertEqual(resumed["result"]["target_work"], result["target_work"])
                    self.assertEqual(resumed["result"]["counts"], result["counts"])
                    self.assertEqual((work / "manifest.json").read_bytes(), old_manifest_bytes)
                    is_err, discovered = _call_json(
                        srv,
                        out,
                        5,
                        "bmt_work_discover",
                        {
                            "game": game,
                            "source_path": str(new_xml),
                            "source_kind": "xml",
                            "work_root": str(game_root / "work"),
                        },
                    )
                    self.assertFalse(is_err, discovered)
                    self.assertEqual(discovered["result"]["status"], "resume_project")
                    self.assertEqual(discovered["result"]["resume_work_dir"], result["target_work"])

    def test_tools_list_and_batch_lookup_and_project_start(self) -> None:
        out = io.StringIO()
        srv = McpStdioServer(stdin=io.StringIO(), stdout=out, stderr=io.StringIO(), profiles=load_profiles_json())

        tl = _rpc(srv, out, 1, "tools/list", {})
        names = [t["name"] for t in tl["result"]["tools"]]
        self.assertEqual(len(names), 22)
        self.assertIn("bmt_project_extend_scope", names)
        for expected in (
            "bmt_project_start",
            "bmt_work_discover",
            "bmt_resume",
            "bmt_estimate",
            "bmt_update_preview",
            "bmt_update",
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
