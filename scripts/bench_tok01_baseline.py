"""TOK-01 reproducible baseline measurement for the full MCP translation cycle.

Measures UTF-8 byte sizes and call latencies across:
- initialize / tools/list (all current MCP tools)
- bmt_engine_info / bmt_doctor / bmt_progress
- bmt_project_open / bmt_task_next / bmt_glossary_lookup / bmt_task_submit / bmt_finalize(dry_run)
Strictly synthetic XML, zero live LLM calls, no private mod text saved.

Run:
    python scripts/bench_tok01_baseline.py
"""
from __future__ import annotations

import json
import platform
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CLI_PY = ROOT / "bethesda_translate.py"

SYNTH_XML = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    "<DocumentElement>\n"
    "  <ESP><GRUP>MISC</GRUP><ID>00000001</ID><EDID>IronKeyItem</EDID><CHAMP>FULL</CHAMP>"
    "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Iron Key</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
    "  <ESP><GRUP>DIAL</GRUP><ID>00000002</ID><EDID>GuardGreet</EDID><CHAMP>FULL</CHAMP>"
    "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Halt!</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
    "  <ESP><GRUP>INFO</GRUP><ID>00000003</ID><EDID>GuardGreet</EDID><CHAMP>NAM1</CHAMP>"
    "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Show me the Iron Key before you pass.</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
    "  <ESP><GRUP>QUST</GRUP><ID>00000004</ID><EDID>MainQuest</EDID><CHAMP>CNAM</CHAMP>"
    "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Deliver the Iron Key to the captain.</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
    "  <ESP><GRUP>BOOK</GRUP><ID>00000005</ID><EDID>KeyNote</EDID><CHAMP>DESC</CHAMP>"
    "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>The Iron Key opens the north gate at dawn. Keep it safe.</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
    "  <ESP><GRUP>SCPT</GRUP><ID>00000006</ID><EDID>GateScript</EDID><CHAMP>SCTX</CHAMP>"
    "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Begin GateScript\nEnd GateScript</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
    "</DocumentElement>\n"
)


def _utf8_bytes(obj: Any) -> int:
    return len(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def _pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 2)


def _explain_bdd_queries(db_path: Path) -> dict[str, list[str]]:
    if not db_path.is_file():
        return {}
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        plans: dict[str, list[str]] = {}
        queries = {
            "exact_lower": ("SELECT grup, champ, edid, orig, trad FROM bdd WHERE orig_lower = ?", ("imperial city",)),
            "normalized": (
                "SELECT grup, champ, edid, orig, trad FROM bdd WHERE lower(orig_norm) = ? AND orig_lower <> ?",
                ("imperial city", "imperial city"),
            ),
            "like_contains": (
                "SELECT grup, champ, edid, orig, trad FROM bdd WHERE orig_lower LIKE ? ESCAPE '\\' LIMIT 1000",
                ("%iron%",),
            ),
        }
        for name, (sql, params) in queries.items():
            rows = conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()
            plans[name] = [str(r[-1]) for r in rows]
        return plans
    finally:
        conn.close()


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="tok01_") as td:
        base = Path(td)
        xml = base / "tok01_synth.xml"
        work = base / "work"
        xml.write_text(SYNTH_XML, encoding="utf-8")

        prep = subprocess.run(
            [sys.executable, str(CLI_PY), "--game", "oblivion", "start", str(xml), "--work", str(work)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(ROOT),
        )
        assert prep.returncode == 0, prep.stderr

        proc = subprocess.Popen(
            [sys.executable, str(CLI_PY), "mcp", "--stdio", "--allowed-root", str(base)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert proc.stdin and proc.stdout
        measurements: list[dict[str, Any]] = []
        seq = 0

        def call(label: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
            nonlocal seq
            seq += 1
            req = {"jsonrpc": "2.0", "id": seq, "method": method, "params": params}
            t0 = time.perf_counter()
            proc.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
            proc.stdin.flush()
            raw = proc.stdout.readline()
            dt = round((time.perf_counter() - t0) * 1000.0, 2)
            resp = json.loads(raw)
            measurements.append({
                "call": label,
                "request_bytes": _utf8_bytes(req),
                "response_bytes": len(raw.encode("utf-8")),
                "latency_ms": dt,
                "is_error": bool((resp.get("result") or {}).get("isError")) or ("error" in resp),
            })
            return resp

        try:
            call("initialize", "initialize", {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "tok01-bench", "version": "1.0.0"},
            })
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}) + "\n")
            proc.stdin.flush()
            tools_resp = call("tools/list", "tools/list", {})
            tool_count = len(((tools_resp.get("result") or {}).get("tools") or []))
            call("bmt_engine_info", "tools/call", {"name": "bmt_engine_info", "arguments": {}})
            call("bmt_doctor", "tools/call", {"name": "bmt_doctor", "arguments": {"game": "oblivion"}})
            call("bmt_project_open", "tools/call", {
                "name": "bmt_project_open",
                "arguments": {"work_dir": str(work), "xml_path": str(xml), "game": "oblivion", "read_only": False},
            })
            call("bmt_progress", "tools/call", {"name": "bmt_progress", "arguments": {}})
            call("bmt_glossary_lookup_exact", "tools/call", {
                "name": "bmt_glossary_lookup",
                "arguments": {"query": "Spellsword", "source": "bdd", "limit": 10},
            })
            next_resp = call("bmt_task_next", "tools/call", {
                "name": "bmt_task_next",
                "arguments": {"pack_scenes": True, "inline": True},
            })
            next_text = (((next_resp.get("result") or {}).get("content") or [{}])[0].get("text") or "{}")
            next_data = ((json.loads(next_text).get("result") or {}).get("data") or {})
            if next_data.get("task_id"):
                payload = next_data.get("task_payload") or {}
                targets = payload.get("targets") or {}
                trans = {k: str(v) for k, v in targets.items()}
                call("bmt_task_submit", "tools/call", {
                    "name": "bmt_task_submit",
                    "arguments": {
                        "task_id": str(next_data["task_id"]),
                        "op_id": "tok01_sub_1",
                        "next": True,
                        "response": {
                            "task_id": str(next_data["task_id"]),
                            "dispatch_id": str(next_data.get("dispatch_id") or ""),
                            "project_id": str(next_data.get("project_id") or ""),
                            "translations": trans,
                        },
                    },
                })
            call("bmt_finalize_dry_run", "tools/call", {
                "name": "bmt_finalize",
                "arguments": {"xml_path": str(xml), "output_path": str(base / "out.xml"), "dry_run": True},
            })
        finally:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
            proc.terminate()
            proc.wait(timeout=5)

    latencies = [m["latency_ms"] for m in measurements]
    resp_sizes = [m["response_bytes"] for m in measurements]
    obl_bdd = ROOT / "data" / "oblivion" / "bdd.sqlite"
    report = {
        "schema_version": 1,
        "date": "2026-12-31",
        "os": f"{platform.system()} {platform.release()} ({platform.version()})",
        "python": platform.python_version(),
        "live_llm_calls": 0,
        "client_billed_tokens": None,  # нет измерения (replay/protocol only)
        "mcp_tool_count": tool_count,
        "tools_list_bytes": next((m["response_bytes"] for m in measurements if m["call"] == "tools/list"), 0),
        "total_request_bytes": sum(m["request_bytes"] for m in measurements),
        "total_response_bytes": sum(resp_sizes),
        "median_response_bytes": round(statistics.median(resp_sizes), 2),
        "p95_response_bytes": _pct([float(x) for x in resp_sizes], 95),
        "median_latency_ms": round(statistics.median(latencies), 2),
        "p95_latency_ms": _pct(latencies, 95),
        "explain_query_plan_oblivion": _explain_bdd_queries(obl_bdd),
        "calls": measurements,
    }
    out = ROOT / "reports" / "tok01_baseline.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"TOK01_SAVED: {out}")
    print(f"tools={tool_count} tools_list_bytes={report['tools_list_bytes']} total_resp_bytes={report['total_response_bytes']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
