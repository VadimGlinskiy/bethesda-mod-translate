"""Tests for targeted policy audit and repair of already-accepted out/*.json rows."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from translator import eet_tool_impl, pipeline
from translator.game_profiles import load_profiles_json, scoped_game_profile
from translator.mcp_server import McpStdioServer
from translator.policy_repair import scan_accepted_policy_violations
from translator.state import ProjectState
from translator.work_maintenance import verify_output


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _write_mini_bdd(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE bdd (grup TEXT, champ TEXT, edid TEXT, orig TEXT, orig_norm TEXT, orig_lower TEXT, trad TEXT)"
    )
    conn.execute(
        "INSERT INTO bdd VALUES ('MISC', 'FULL', 'IronKey', 'Iron Key', 'iron key', 'iron key', 'Железный ключ')"
    )
    conn.commit()
    conn.close()


def _rpc(srv: McpStdioServer, out: io.StringIO, req_id: int, method: str, params: dict) -> dict:
    out.seek(0)
    out.truncate(0)
    srv.handle_line(json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}))
    line = out.getvalue().strip()
    return json.loads(line)


class PolicyRepairTests(unittest.TestCase):
    def _build_project(self, root: Path) -> tuple[Path, Path, Path]:
        bdd = root / "bdd.sqlite"
        _write_mini_bdd(bdd)
        xml = root / "mod.xml"
        work = root / "work"
        xml.write_text(
            '<?xml version="1.0" encoding="utf-8"?>'
            "<DocumentElement>"
            "<ESP><GRUP>MISC</GRUP><ID>00000001</ID><EDID>CleanBdd</EDID><CHAMP>FULL</CHAMP>"
            "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Clean item</ORIGINAL><TRADUIT /></ESP>"
            "<ESP><GRUP>INFO</GRUP><ID>00000002</ID><EDID>BadBdd</EDID><CHAMP>NAM1</CHAMP>"
            "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Damn you!</ORIGINAL><TRADUIT /></ESP>"
            "<ESP><GRUP>INFO</GRUP><ID>00000003</ID><EDID>BadChunk</EDID><CHAMP>NAM1</CHAMP>"
            "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>What the hell?</ORIGINAL><TRADUIT /></ESP>"
            "</DocumentElement>",
            encoding="utf-8",
        )
        with scoped_game_profile("oblivion", bdd_override=str(bdd)):
            with contextlib.redirect_stdout(io.StringIO()):
                eet_tool_impl.cmd_prepare(
                    argparse.Namespace(
                        mod_xml=str(xml),
                        work=str(work),
                        db=str(bdd),
                        tm=None,
                        chunk_words=8000,
                        only=None,
                        force=False,
                    )
                )
        # Simulate auto-populated out/_bdd_auto.json with rows NOT in state.records.
        bdd_auto = work / "out" / "_bdd_auto.json"
        bdd_auto.write_text(
            json.dumps({"0": "Чистый предмет", "1": "Сука!"}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        reg = json.loads((work / "output_registry.json").read_text(encoding="utf-8"))
        reg["outputs"]["out/_bdd_auto.json"] = {
            "kind": "bdd_auto",
            "expected_indices": [0, 1],
            "required": True,
            "allow_partial": True,
        }
        reg_path = work / "output_registry.json"
        reg_path.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")
        manifest_path = work / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["output_registry"]["sha256"] = hashlib.sha256(reg_path.read_bytes()).hexdigest()
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

        # Simulate a closed DONE chunk containing an old profane translation.
        chunk_rel = next(
            k for k, v in reg["outputs"].items()
            if not Path(k).name.startswith("_") and v.get("chunk") and 2 in v.get("expected_indices", [])
        )
        chunk_name = Path(chunk_rel).stem
        chunk_file = work / chunk_rel
        chunk_file.write_text(json.dumps({"2": "Блядь, что за черт?"}, ensure_ascii=False), encoding="utf-8")
        state = ProjectState(work)
        state.init_schema(
            source_xml_sha256=manifest["source_xml_sha256"],
            mod_xml=str(xml.resolve()),
            total_esps=3,
        )
        state.record_task_submission(
            task_id="old_done_chunk",
            accepted={
                2: {
                    "chunk": chunk_name,
                    "output_rel": chunk_rel,
                    "orig_sha256": _sha256_text("What the hell?"),
                    "translation": "Блядь, что за черт?",
                    "warnings": [],
                }
            },
            rejected={},
            close_task=True,
            response_sha256="seed",
            allow_validated_override=True,
        )
        return xml, work, bdd

    def test_scan_enqueue_idempotent_and_repair_both_bdd_auto_and_chunk(self) -> None:
        with tempfile.TemporaryDirectory(prefix="bmt_policy_repair_") as td:
            root = Path(td)
            xml, work, bdd = self._build_project(root)
            orig_xml_bytes = xml.read_bytes()
            orig_bdd_bytes = bdd.read_bytes()

            with scoped_game_profile("oblivion", bdd_override=str(bdd)):
                # Read-only scan creates nothing.
                ro = scan_accepted_policy_violations(eet_tool_impl, work, rule="explicit_profanity", enqueue=False)
                self.assertEqual(ro["total_violations"], 2)
                self.assertEqual(ro["by_origin"], {"bdd_auto": 1, "chunk": 1})
                self.assertFalse((work / "reports" / "review.jsonl").exists())
                limited = scan_accepted_policy_violations(
                    eet_tool_impl, work, rule="explicit_profanity", enqueue=False, limit=1
                )
                self.assertEqual(len(limited["items"]), 1)
                self.assertTrue(limited["truncated"])

                # Enqueue is idempotent.
                eq1 = scan_accepted_policy_violations(eet_tool_impl, work, rule="explicit_profanity", enqueue=True)
                eq2 = scan_accepted_policy_violations(eet_tool_impl, work, rule="explicit_profanity", enqueue=True)
                self.assertEqual(eq1["enqueued"], 2)
                self.assertEqual(eq2["enqueued"], 0)
                self.assertEqual(eq2["already_queued"], 2)

                # Export picks up both items.
                exp = root / "review_export.jsonl"
                with contextlib.redirect_stdout(io.StringIO()):
                    pipeline.cmd_export_review(eet_tool_impl, argparse.Namespace(work=str(work), output=str(exp)))
                rows = [json.loads(ln) for ln in exp.read_text(encoding="utf-8").splitlines() if ln.strip()]
                self.assertEqual([r["idx"] for r in rows], [1, 2])

                # Still-profane replacement is rejected before modifying out/*.json.
                bad_in = root / "bad_fix.jsonl"
                bad_row = dict(rows[0], proposed_translation="Пиздец!")
                bad_in.write_text(json.dumps(bad_row, ensure_ascii=False) + "\n", encoding="utf-8")
                with self.assertRaises(SystemExit) as bad_ctx, contextlib.redirect_stderr(io.StringIO()):
                    pipeline.cmd_import_review(eet_tool_impl, argparse.Namespace(work=str(work), input=str(bad_in), author="qa"))
                self.assertEqual(bad_ctx.exception.code, 3)

                # Valid replacements patch both out/_bdd_auto.json (preserving idx 0) and DONE chunk.
                fix_in = root / "good_fix.jsonl"
                fixes = [
                    dict(rows[0], proposed_translation="Проклятье!"),
                    dict(rows[1], proposed_translation="Черт побери, что это?"),
                ]
                fix_in.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in fixes) + "\n", encoding="utf-8")
                with contextlib.redirect_stdout(io.StringIO()):
                    pipeline.cmd_import_review(eet_tool_impl, argparse.Namespace(work=str(work), input=str(fix_in), author="qa"))

                # Untouched row 0 in _bdd_auto.json is preserved and backup exists.
                bdd_after = json.loads((work / "out" / "_bdd_auto.json").read_text(encoding="utf-8"))
                self.assertEqual(bdd_after, {"0": "Чистый предмет", "1": "Проклятье!"})
                backups = list((work / "state" / "backups" / "pre_policy_repair").glob("_bdd_auto.json.*.bak"))
                self.assertEqual(len(backups), 1)

                # Re-scan reports zero violations, review log marked resolved, source XML & BDD untouched.
                after = scan_accepted_policy_violations(eet_tool_impl, work, rule="explicit_profanity", enqueue=False)
                self.assertEqual(after["total_violations"], 0)
                rev_rows = [json.loads(ln) for ln in (work / "reports" / "review.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
                self.assertTrue(all(r["decision"] == "resolved" for r in rev_rows))
                self.assertEqual(xml.read_bytes(), orig_xml_bytes)
                self.assertEqual(bdd.read_bytes(), orig_bdd_bytes)

                # Assembled output passes verify_output().
                out_xml = root / "mod_ru.xml"
                out_xml.write_text(
                    '<?xml version="1.0" encoding="utf-8"?>'
                    "<DocumentElement>"
                    "<ESP><GRUP>MISC</GRUP><ID>00000001</ID><EDID>CleanBdd</EDID><CHAMP>FULL</CHAMP>"
                    "<INDEX>0</INDEX><STATUS>50</STATUS><ORIGINAL>Clean item</ORIGINAL><TRADUIT>Чистый предмет</TRADUIT></ESP>"
                    "<ESP><GRUP>INFO</GRUP><ID>00000002</ID><EDID>BadBdd</EDID><CHAMP>NAM1</CHAMP>"
                    "<INDEX>0</INDEX><STATUS>50</STATUS><ORIGINAL>Damn you!</ORIGINAL><TRADUIT>Проклятье!</TRADUIT></ESP>"
                    "<ESP><GRUP>INFO</GRUP><ID>00000003</ID><EDID>BadChunk</EDID><CHAMP>NAM1</CHAMP>"
                    "<INDEX>0</INDEX><STATUS>50</STATUS><ORIGINAL>What the hell?</ORIGINAL><TRADUIT>Черт побери, что это?</TRADUIT></ESP>"
                    "</DocumentElement>",
                    encoding="utf-8",
                )
                self.assertTrue(verify_output(eet_tool_impl, work, xml, out_xml)["ok"])

    def test_mcp_audit_policy_respects_read_only_and_parity(self) -> None:
        with tempfile.TemporaryDirectory(prefix="bmt_policy_mcp_") as td:
            root = Path(td)
            xml, work, _bdd = self._build_project(root)
            out = io.StringIO()
            srv = McpStdioServer(stdin=io.StringIO(), stdout=out, stderr=io.StringIO(), profiles=load_profiles_json())
            srv.allowed_roots = [root.resolve()]

            _rpc(srv, out, 1, "initialize", {})
            _rpc(
                srv, out, 2, "tools/call",
                {"name": "bmt_project_open", "arguments": {"work_dir": str(work), "xml_path": str(xml), "game": "oblivion", "read_only": True}},
            )
            ro_scan = _rpc(
                srv, out, 3, "tools/call",
                {"name": "bmt_review_items", "arguments": {"action": "audit_policy", "rule": "explicit_profanity", "enqueue": False, "only": ["dialogue"]}},
            )
            self.assertFalse(ro_scan["result"]["isError"], ro_scan)
            payload = json.loads(ro_scan["result"]["content"][0]["text"])
            self.assertEqual(payload["result"]["total_violations"], 2)
            self.assertEqual(payload["result"]["effective_only"], ["dialogue"])

            ro_enq = _rpc(
                srv, out, 4, "tools/call",
                {"name": "bmt_review_items", "arguments": {"action": "audit_policy", "rule": "explicit_profanity", "enqueue": True}},
            )
            self.assertTrue(ro_enq["result"]["isError"])
            self.assertIn("read_only", ro_enq["result"]["content"][0]["text"])

    def test_mcp_task_next_enqueues_scoped_policy_repairs_and_progress_reports_them(self) -> None:
        with tempfile.TemporaryDirectory(prefix="bmt_policy_task_next_") as td:
            root = Path(td)
            xml, work, _bdd = self._build_project(root)
            bdd_auto = work / "out" / "_bdd_auto.json"
            auto_rows = json.loads(bdd_auto.read_text(encoding="utf-8"))
            auto_rows["0"] = "Сука!"
            bdd_auto.write_text(json.dumps(auto_rows, ensure_ascii=False), encoding="utf-8")

            out = io.StringIO()
            srv = McpStdioServer(stdin=io.StringIO(), stdout=out, stderr=io.StringIO(), profiles=load_profiles_json())
            srv.allowed_roots = [root.resolve()]
            _rpc(srv, out, 1, "initialize", {})
            opened = _rpc(
                srv, out, 2, "tools/call",
                {"name": "bmt_project_open", "arguments": {"work_dir": str(work), "xml_path": str(xml), "game": "oblivion", "read_only": False}},
            )
            self.assertFalse(opened["result"]["isError"], opened)

            progress = _rpc(
                srv, out, 3, "tools/call",
                {"name": "bmt_progress", "arguments": {"only": ["dialogue"]}},
            )
            progress_payload = json.loads(progress["result"]["content"][0]["text"])["result"]
            self.assertEqual(progress_payload["policy_blockers"]["total_violations"], 2)

            nxt = _rpc(
                srv, out, 4, "tools/call",
                {"name": "bmt_task_next", "arguments": {"only": ["dialogue"], "pack_scenes": True, "inline": True}},
            )
            next_payload = json.loads(nxt["result"]["content"][0]["text"])["result"]["data"]
            self.assertEqual(next_payload["state"], "review_required", next_payload)
            self.assertEqual(next_payload["policy_repair"]["total_violations"], 2)
            self.assertEqual(next_payload["policy_repair"]["enqueued"], 2)
            self.assertEqual(next_payload["policy_repair"]["effective_only"], ["dialogue"])
            self.assertEqual(len(next_payload["policy_repair"]["items"]), 2)
            self.assertFalse(next_payload["policy_repair"]["truncated"])
            self.assertEqual(next_payload["next_action"]["action"], "review_items")

            repeated = _rpc(
                srv, out, 5, "tools/call",
                {"name": "bmt_task_next", "arguments": {"only": ["dialogue"], "pack_scenes": True, "inline": True}},
            )
            repeated_payload = json.loads(repeated["result"]["content"][0]["text"])["result"]["data"]
            self.assertEqual(repeated_payload["policy_repair"]["enqueued"], 0)
            self.assertEqual(repeated_payload["policy_repair"]["already_queued"], 2)

            review_rows = [
                json.loads(line)
                for line in (work / "reports" / "review.jsonl").read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual({row["idx"] for row in review_rows}, {1, 2})

            exported = _rpc(
                srv, out, 6, "tools/call",
                {"name": "bmt_review_items", "arguments": {"action": "export", "limit": 1, "offset": 0}},
            )
            first_page = json.loads(exported["result"]["content"][0]["text"])["result"]
            self.assertEqual(first_page["total"], 2)
            self.assertTrue(first_page["truncated"])
            self.assertEqual(first_page["next_offset"], 1)
            next_page = _rpc(
                srv, out, 7, "tools/call",
                {"name": "bmt_review_items", "arguments": {"action": "export", "limit": 1, "offset": 1}},
            )
            second_page = json.loads(next_page["result"]["content"][0]["text"])["result"]
            self.assertEqual(second_page["items"][0]["idx"], 2)
            self.assertIsNone(second_page["next_offset"])
            exported_items = first_page["items"] + second_page["items"]
            repairs = [
                {
                    "idx": row["idx"],
                    "source_xml_sha256": row["source_xml_sha256"],
                    "orig_sha256": row["orig_sha256"],
                    "proposed_translation": "Проклятье.",
                }
                for row in exported_items
            ]
            imported = _rpc(
                srv, out, 8, "tools/call",
                {"name": "bmt_review_items", "arguments": {"action": "import", "items": repairs}},
            )
            self.assertFalse(imported["result"]["isError"], imported)

            resumed = _rpc(
                srv, out, 9, "tools/call",
                {"name": "bmt_task_next", "arguments": {"only": ["dialogue"], "pack_scenes": True, "inline": True}},
            )
            resumed_payload = json.loads(resumed["result"]["content"][0]["text"])["result"]["data"]
            self.assertNotEqual(resumed_payload["state"], "blocked", resumed_payload)

            entity_progress = _rpc(
                srv, out, 10, "tools/call",
                {"name": "bmt_progress", "arguments": {"only": ["entity"]}},
            )
            entity_payload = json.loads(entity_progress["result"]["content"][0]["text"])["result"]
            self.assertEqual(entity_payload["policy_blockers"]["total_violations"], 1)


if __name__ == "__main__":
    unittest.main()
