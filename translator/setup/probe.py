"""Live MCP stdio handshake and contract probe (SET-10)."""
from __future__ import annotations

import json
import subprocess
from typing import Any

REQUIRED_MCP_TOOLS: frozenset[str] = frozenset({
    "bmt_engine_info",
    "bmt_project_inspect",
    "bmt_work_discover",
    "bmt_project_open",
    "bmt_project_close",
    "bmt_progress",
    "bmt_doctor",
    "bmt_glossary_lookup",
    "bmt_task_next",
    "bmt_task_submit",
    "bmt_operation_status",
    "bmt_finalize",
})


def _send(proc: subprocess.Popen[str], msg: dict[str, Any]) -> None:
    assert proc.stdin is not None
    proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
    proc.stdin.flush()


def _recv_id(proc: subprocess.Popen[str], target_id: int, stray: list[str]) -> dict[str, Any]:
    assert proc.stdout is not None
    while True:
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError("EOF from MCP server")
        raw = line.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            stray.append(raw[:160])
            continue
        if isinstance(obj, dict) and obj.get("id") == target_id:
            return obj


def probe_mcp_stdio(command_argv: list[str], *, timeout: float = 15.0) -> dict[str, Any]:
    """Launch the exact MCP command array and verify initialize, tools/list, engine_info, and doctor."""
    if not command_argv:
        return {"ok": False, "status": "broken", "error": {"code": "empty_command", "message": "Empty MCP command"}}
    stray: list[str] = []
    proc: subprocess.Popen[str] | None = None
    try:
        proc = subprocess.Popen(
            command_argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
        )
        _send(proc, {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "bmt-doctor", "version": "1.0.0"},
            },
        })
        init_resp = _recv_id(proc, 1, stray)
        if "error" in init_resp:
            return {"ok": False, "status": "broken", "error": init_resp["error"], "stray_stdout": stray}
        server_info = (init_resp.get("result") or {}).get("serverInfo") or {}
        proto_ver = (init_resp.get("result") or {}).get("protocolVersion")

        _send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        _send(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools_resp = _recv_id(proc, 2, stray)
        if "error" in tools_resp:
            return {"ok": False, "status": "broken", "error": tools_resp["error"], "stray_stdout": stray}
        tools = (tools_resp.get("result") or {}).get("tools") or []
        tool_names = {t.get("name") for t in tools if isinstance(t, dict)}
        missing_required = sorted(REQUIRED_MCP_TOOLS - tool_names)

        _send(proc, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "bmt_engine_info", "arguments": {}}})
        info_resp = _recv_id(proc, 3, stray)
        info_err = bool((info_resp.get("result") or {}).get("isError")) or ("error" in info_resp)

        _send(proc, {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "bmt_doctor", "arguments": {}}})
        doc_resp = _recv_id(proc, 4, stray)
        doc_err = bool((doc_resp.get("result") or {}).get("isError")) or ("error" in doc_resp)

        ok = (not missing_required) and (not info_err) and (not doc_err)
        return {
            "ok": ok,
            "status": "server_verified" if ok else "broken",
            "protocol_version": proto_ver,
            "server_info": server_info,
            "tool_count": len(tool_names),
            "missing_required_tools": missing_required,
            "engine_info_ok": not info_err,
            "doctor_ok": not doc_err,
            "stray_stdout": stray,
        }
    except Exception as exc:
        return {"ok": False, "status": "broken", "error": {"code": "probe_failed", "message": str(exc)}, "stray_stdout": stray}
    finally:
        if proc is not None:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
