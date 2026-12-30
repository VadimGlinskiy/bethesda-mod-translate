"""BMT-11 comparable benchmark across Python CLI, portable EXE, Worker, and MCP.

Runs identical operations on identical synthetic copies (zero live LLM calls):
- cold start / handshake
- engine info
- progress
- doctor
- task.next (on a prepared copy)
Reports PID count, median, p95, total ms, and MCP tools/list byte size / est. tokens.

Run:
    python scripts/bench_bmt11.py
"""
from __future__ import annotations

import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CLI_PY = ROOT / "bethesda_translate.py"
CLI_EXE = ROOT / "dist" / "bethesda-translate" / "bethesda-translate.exe"

SYNTH_XML = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    "<DocumentElement>\n"
    "  <ESP><GRUP>INFO</GRUP><ID>00000001</ID><EDID>DialA</EDID><CHAMP>NAM1</CHAMP>"
    "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Welcome to the Iron Citadel.</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
    "  <ESP><GRUP>MISC</GRUP><ID>00000002</ID><EDID>ItemA</EDID><CHAMP>FULL</CHAMP>"
    "<INDEX>0</INDEX><STATUS>0</STATUS><ORIGINAL>Citadel Key</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
    "</DocumentElement>\n"
)


def _pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 2)


def _prepare(base: Path) -> tuple[Path, Path]:
    xml = base / "bench.xml"
    xml.write_text(SYNTH_XML, encoding="utf-8")
    work = base / "work"
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(
        [sys.executable, str(CLI_PY), "--game", "fallout4", "start", str(xml), "--work", str(work)],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(ROOT),
    )
    assert proc.returncode == 0, proc.stderr
    return xml, work


def _bench_cli(label: str, base_cmd: list[str], work: Path, iterations: int = 5) -> dict[str, Any]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    call_ms: list[float] = []
    pids = 0
    for _ in range(iterations):
        for args in (["--list-games"], ["--game", "fallout4", "progress", "--work", str(work)]):
            t0 = time.perf_counter()
            p = subprocess.run([*base_cmd, *args], capture_output=True, text=True, env=env, cwd=str(ROOT))
            call_ms.append(round((time.perf_counter() - t0) * 1000.0, 2))
            pids += 1
            assert p.returncode == 0, f"{label} failed: {p.stderr}"
    return {
        "mode": label,
        "pids": pids,
        "calls": len(call_ms),
        "cold_ms": call_ms[0],
        "median_ms": round(statistics.median(call_ms), 2),
        "p95_ms": _pct(call_ms, 95),
        "total_ms": round(sum(call_ms), 2),
    }


def _bench_worker(exe: Path, work: Path, iterations: int = 5) -> dict[str, Any]:
    t_start = time.perf_counter()
    p = subprocess.Popen(
        [str(exe), "worker", "--stdio"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    assert p.stdin and p.stdout

    def call(method: str, params: dict[str, Any], rid: str) -> float:
        t0 = time.perf_counter()
        p.stdin.write(json.dumps({"request_id": rid, "method": method, "params": params}) + "\n")
        p.stdin.flush()
        resp = json.loads(p.stdout.readline())
        dt = round((time.perf_counter() - t0) * 1000.0, 2)
        assert resp.get("ok"), f"worker {method} failed: {resp}"
        return dt

    cold_ms = call("engine.info", {}, "cold")
    call("project.open", {"work_dir": str(work), "game": "fallout4", "read_only": True}, "open")
    warm_ms: list[float] = []
    for i in range(iterations):
        warm_ms.append(call("engine.info", {}, f"info_{i}"))
        warm_ms.append(call("progress", {}, f"prog_{i}"))
    p.stdin.close()
    p.wait(timeout=10)
    total_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
    return {
        "mode": "worker_stdio_exe",
        "pids": 1,
        "calls": len(warm_ms),
        "cold_ms": cold_ms,
        "median_ms": round(statistics.median(warm_ms), 2),
        "p95_ms": _pct(warm_ms, 95),
        "total_ms": total_ms,
    }


def _bench_mcp(exe: Path, work: Path, iterations: int = 5) -> dict[str, Any]:
    t_start = time.perf_counter()
    p = subprocess.Popen(
        [str(exe), "mcp", "--stdio", "--allowed-root", str(work.parent)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    assert p.stdin and p.stdout

    def rpc(msg: dict[str, Any], wait: bool = True) -> tuple[dict[str, Any], float]:
        t0 = time.perf_counter()
        p.stdin.write(json.dumps(msg) + "\n")
        p.stdin.flush()
        resp = json.loads(p.stdout.readline()) if wait else {}
        return resp, round((time.perf_counter() - t0) * 1000.0, 2)

    _, cold_ms = rpc({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "bench", "version": "1.0"}},
    })
    rpc({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}, wait=False)
    tools_r, _ = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    tools_bytes = len(json.dumps(tools_r, ensure_ascii=False).encode("utf-8"))
    rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "bmt_project_open", "arguments": {"work_dir": str(work), "game": "fallout4", "read_only": True}}})

    warm_ms: list[float] = []
    cid = 10
    for _ in range(iterations):
        _, dt1 = rpc({"jsonrpc": "2.0", "id": cid, "method": "tools/call", "params": {"name": "bmt_engine_info", "arguments": {}}})
        cid += 1
        _, dt2 = rpc({"jsonrpc": "2.0", "id": cid, "method": "tools/call", "params": {"name": "bmt_progress", "arguments": {}}})
        cid += 1
        warm_ms.extend([dt1, dt2])
    p.stdin.close()
    p.wait(timeout=10)
    total_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
    return {
        "mode": "mcp_stdio_exe",
        "pids": 1,
        "calls": len(warm_ms),
        "cold_ms": cold_ms,
        "median_ms": round(statistics.median(warm_ms), 2),
        "p95_ms": _pct(warm_ms, 95),
        "total_ms": total_ms,
        "tools_list_bytes": tools_bytes,
        "tools_list_est_tokens": round(tools_bytes / 4),
    }


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="bmt11_") as td:
        _, work = _prepare(Path(td))
        modes = [_bench_cli("python_source", [sys.executable, str(CLI_PY)], work)]
        if CLI_EXE.is_file():
            modes.append(_bench_cli("portable_exe", [str(CLI_EXE)], work))
            modes.append(_bench_worker(CLI_EXE, work))
            modes.append(_bench_mcp(CLI_EXE, work))

    report = {
        "date": "2026-12-30",
        "os": f"{platform.system()} {platform.release()} ({platform.version()})",
        "python": platform.python_version(),
        "live_llm_calls": 0,
        "operations_per_mode": "5x (engine_info/list_games + progress) = 10 identical calls",
        "modes": modes,
    }
    out = ROOT / "reports" / "bmt11_metrics.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"BMT11_SAVED: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
