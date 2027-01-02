"""Tests for WM-07 local MCP stdio server (handshake, tools/list, tools/call, path guard, clean EOF)."""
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


class Wm07McpServerTests(unittest.TestCase):
    def test_server_restart_tool_reexecutes_and_keeps_mcp_transport(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proc = subprocess.Popen(
                [sys.executable, str(CLI), "mcp", "--stdio", "--allowed-root", td],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                cwd=td,
            )
            assert proc.stdin is not None and proc.stdout is not None
            def send(message: dict) -> None:
                proc.stdin.write(json.dumps(message) + "\n")
                proc.stdin.flush()

            def receive() -> dict:
                return json.loads(proc.stdout.readline())

            def cleanup() -> None:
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

            try:
                send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
                self.assertEqual(receive()["id"], 1)
                send({"jsonrpc": "2.0", "method": "notifications/initialized"})
                send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
                tool_list = receive()
                self.assertIn("bmt_server_restart", [tool["name"] for tool in tool_list["result"]["tools"]])
                send({
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "bmt_server_restart", "arguments": {}},
                })
                restart = receive()
                self.assertEqual(restart["id"], 3)
                self.assertFalse(restart["result"]["isError"])
                self.assertIn("restart_requested", restart["result"]["content"][0]["text"])
                send({"jsonrpc": "2.0", "id": 4, "method": "ping", "params": {}})
                ping = receive()
                self.assertEqual(ping, {"jsonrpc": "2.0", "id": 4, "result": {}})
                proc.stdin.close()
                self.assertEqual(proc.wait(timeout=5.0), 0)
                self.assertEqual(proc.stdout.readline(), "")
            finally:
                cleanup()

    def test_mcp_stdio_handshake_tools_and_allowed_root_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            allowed = Path(td) / "allowed"
            outside = Path(td) / "outside"
            wd = allowed / "work"
            wd.mkdir(parents=True)
            outside.mkdir()
            xml = allowed / "mod.xml"
            xml.write_bytes(b"<DocumentElement/>")
            (wd / "manifest.json").write_text(
                json.dumps(
                    {
                        "game": "skyrim",
                        "project_id": "mcp_p1",
                        "source_xml_sha256": hashlib.sha256(xml.read_bytes()).hexdigest(),
                    }
                ),
                encoding="utf-8",
            )

            proc = subprocess.Popen(
                [sys.executable, str(CLI), "mcp", "--stdio", "--allowed-root", str(allowed)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                cwd=td,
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

            def rpc(msg: dict) -> dict:
                proc.stdin.write(json.dumps(msg) + "\n")
                proc.stdin.flush()
                return json.loads(proc.stdout.readline())

            init = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            self.assertEqual(init["result"]["serverInfo"]["name"], "bethesda-mod-translate")

            # Notification expects no response
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
            proc.stdin.flush()

            tl = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            names = [t["name"] for t in tl["result"]["tools"]]
            self.assertIn("bmt_engine_info", names)
            self.assertIn("bmt_project_open", names)
            self.assertIn("bmt_update", names)
            for removed in (
                "bmt_plugin_inspect",
                "bmt_plugin_start",
                "bmt_plugin_migrate_xml",
                "bmt_plugin_finalize",
                "bmt_plugin_verify",
                "bmt_plugin_diff",
                "bmt_plugin_update_preview",
                "bmt_plugin_update",
            ):
                self.assertNotIn(removed, names)
            self.assertEqual(len(names), len(set(names)))  # No conflicting duplicate tool names

            c_info = rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "bmt_engine_info", "arguments": {}}})
            self.assertFalse(c_info["result"]["isError"])

            c_open = rpc({
                "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                "params": {"name": "bmt_project_open", "arguments": {"work_dir": str(wd), "xml_path": str(xml)}},
            })
            self.assertFalse(c_open["result"]["isError"])

            # Path traversal outside --allowed-root must be rejected
            c_esc = rpc({
                "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                "params": {"name": "bmt_project_inspect", "arguments": {"work_dir": str(outside)}},
            })
            self.assertTrue(c_esc["result"]["isError"])
            self.assertIn("forbidden_path", c_esc["result"]["content"][0]["text"])

            # Unknown tool returns JSON-RPC error -32602
            c_bad = rpc({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "no_such_tool", "arguments": {}}})
            self.assertEqual(c_bad["error"]["code"], -32602)

            # Unknown RPC method returns -32601
            c_meth = rpc({"jsonrpc": "2.0", "id": 7, "method": "unknown/method", "params": {}})
            self.assertEqual(c_meth["error"]["code"], -32601)

            proc.stdin.close()
            self.assertEqual(proc.wait(timeout=10.0), 0)


if __name__ == "__main__":
    unittest.main()
