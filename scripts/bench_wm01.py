"""WM-01 reproducible baseline benchmark for bethesda-mod-translate (CLI source vs portable EXE).

Measures startup/import overhead, per-step cycle latency (start -> progress -> next-task ->
submit-task --next -> finalize --dry-run -> finalize), and process count on a deterministic
synthetic fixture (zero live LLM calls, zero original mod modifications).

Run:
    python scripts/bench_wm01.py
"""
from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CLI_PY = ROOT / "bethesda_translate.py"
CLI_EXE = ROOT / "dist" / "bethesda-translate" / "bethesda-translate.exe"
MANIFEST = ROOT / "translator" / "core" / "manifest.json"
LONDON_XML = Path(r"D:\Projects\ESP\fallout4\LondonWorldSpace_AC4EA662.xml")

SYNTH_XML = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    "<DocumentElement>\n"
    "  <ESP><GRUP>INFO</GRUP><ID>00000001</ID><EDID>DialSceneA</EDID><CHAMP>NAM1</CHAMP><INDEX>0</INDEX><STATUS>0</STATUS>"
    "<ORIGINAL>Welcome to the Iron Citadel, traveler.</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
    "  <ESP><GRUP>INFO</GRUP><ID>00000002</ID><EDID>DialSceneA</EDID><CHAMP>NAM1</CHAMP><INDEX>0</INDEX><STATUS>0</STATUS>"
    "<ORIGINAL>The Iron Citadel stands strong against the raiders.</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
    "  <ESP><GRUP>MISC</GRUP><ID>00000010</ID><EDID>TokenItem</EDID><CHAMP>FULL</CHAMP><INDEX>0</INDEX><STATUS>0</STATUS>"
    "<ORIGINAL>Iron Citadel Key</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
    "  <ESP><GRUP>BOOK</GRUP><ID>00000020</ID><EDID>LongBook</EDID><CHAMP>DESC</CHAMP><INDEX>0</INDEX><STATUS>0</STATUS>"
    "<ORIGINAL>" + ("The Iron Citadel guards the northern pass. " * 25) + "</ORIGINAL><TRADUIT></TRADUIT></ESP>\n"
    "  <ESP><GRUP>INFO</GRUP><ID>00000030</ID><EDID>ScriptGuard</EDID><CHAMP>SCTX</CHAMP><INDEX>0</INDEX><STATUS>0</STATUS>"
    "<ORIGINAL>SetStage MQ01 10</ORIGINAL><TRADUIT>SetStage MQ01 10</TRADUIT></ESP>\n"
    "</DocumentElement>\n"
)


def _run_timed(cmd: list[str]) -> tuple[subprocess.CompletedProcess[str], float]:
    t0 = time.perf_counter()
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=str(ROOT))
    ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return proc, ms


def _measure_mode(label: str, base_cmd: list[str], game: str) -> dict[str, Any]:
    steps: dict[str, Any] = {}
    processes = 0

    p_list, ms_list = _run_timed([*base_cmd, "--list-games"])
    processes += 1
    steps["list_games_ms"] = ms_list
    assert p_list.returncode == 0, f"{label} --list-games failed: {p_list.stderr}"

    p_info, ms_info = _run_timed([*base_cmd, "--game", game, "--info"])
    processes += 1
    steps["info_ms"] = ms_info
    assert p_info.returncode == 0, f"{label} --info failed: {p_info.stderr}"

    with tempfile.TemporaryDirectory(prefix=f"wm01_{label}_") as td:
        tmp = Path(td)
        xml = tmp / "wm01_synth.xml"
        xml.write_text(SYNTH_XML, encoding="utf-8")
        work = tmp / "work"
        out_xml = tmp / "wm01_out.xml"

        p_start, ms_start = _run_timed([*base_cmd, "--game", game, "start", str(xml), "--work", str(work)])
        processes += 1
        steps["start_ms"] = ms_start
        steps["start_rc"] = p_start.returncode

        p_prog, ms_prog = _run_timed([*base_cmd, "--game", game, "progress", "--work", str(work)])
        processes += 1
        steps["progress_ms"] = ms_prog
        steps["progress_rc"] = p_prog.returncode

        p_next, ms_next = _run_timed([*base_cmd, "--game", game, "next-task", "--work", str(work), "--pack-scenes", "--inline"])
        processes += 1
        steps["next_task_ms"] = ms_next
        steps["next_task_rc"] = p_next.returncode

        submit_ms_total = 0.0
        tasks_submitted = 0
        cur_next = p_next
        while cur_next.returncode == 0 and tasks_submitted < 20:
            try:
                nt = json.loads(cur_next.stdout)
            except Exception:
                break
            task_id = nt.get("task_id")
            if not task_id:
                break
            payload = nt.get("task_payload") or {}
            # Build deterministic RU responses matching target keys
            translations: dict[str, str] = {}
            targets = payload.get("targets") or payload.get("items") or []
            if isinstance(targets, list):
                for item in targets:
                    if isinstance(item, dict):
                        k = str(item.get("id", item.get("idx", item.get("key", ""))))
                        if k:
                            translations[k] = "Железная Цитадель — тестовый перевод."
            elif isinstance(targets, dict):
                for k in targets.keys():
                    translations[str(k)] = "Железная Цитадель — тестовый перевод."
            if not translations:
                break
            ans = {
                "project_id": nt.get("project_id", ""),
                "source_xml_sha256": nt.get("source_xml_sha256", ""),
                "task_id": task_id,
                "dispatch_id": nt.get("dispatch_id", ""),
                "translations": translations,
            }
            ans_path = tmp / f"ans_{tasks_submitted}.json"
            ans_path.write_text(json.dumps(ans, ensure_ascii=False), encoding="utf-8")
            p_sub, ms_sub = _run_timed(
                [*base_cmd, "--game", game, "submit-task", "--work", str(work), "--task-id", task_id, "--response", str(ans_path), "--next"]
            )
            processes += 1
            submit_ms_total += ms_sub
            tasks_submitted += 1
            if p_sub.returncode != 0:
                break
            cur_next = p_sub

        steps["tasks_submitted"] = tasks_submitted
        steps["submit_next_total_ms"] = round(submit_ms_total, 1)

        p_dry, ms_dry = _run_timed([*base_cmd, "--game", game, "finalize", str(xml), "--work", str(work), "--output", str(out_xml), "--dry-run"])
        processes += 1
        steps["finalize_dry_run_ms"] = ms_dry
        steps["finalize_dry_run_rc"] = p_dry.returncode

        p_fin, ms_fin = _run_timed([*base_cmd, "--game", game, "finalize", str(xml), "--work", str(work), "--output", str(out_xml)])
        processes += 1
        steps["finalize_ms"] = ms_fin
        steps["finalize_rc"] = p_fin.returncode
        steps["output_created"] = out_xml.is_file()

    overhead_ms = round(
        steps["list_games_ms"]
        + steps["info_ms"]
        + steps["start_ms"]
        + steps["progress_ms"]
        + steps["next_task_ms"]
        + steps["submit_next_total_ms"]
        + steps["finalize_dry_run_ms"]
        + steps["finalize_ms"],
        1,
    )
    return {
        "mode": label,
        "process_spawns": processes,
        "total_cli_overhead_ms": overhead_ms,
        "steps": steps,
    }


def main() -> int:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.is_file() else {}
    report: dict[str, Any] = {
        "date": "2026-12-30",
        "os": f"{platform.system()} {platform.release()} ({platform.version()})",
        "python": platform.python_version(),
        "core_version": manifest.get("core_version", "unknown"),
        "core_modules_count": len(manifest.get("modules", [])),
        "london_worldspace_present": LONDON_XML.is_file(),
        "london_worldspace_mb": round(LONDON_XML.stat().st_size / (1024**2), 2) if LONDON_XML.is_file() else None,
        "modes": [],
    }
    report["modes"].append(_measure_mode("python_source", [sys.executable, str(CLI_PY)], "fallout4"))
    if CLI_EXE.is_file():
        report["modes"].append(_measure_mode("portable_exe", [str(CLI_EXE)], "fallout4"))

    out_json = ROOT / "work" / "wm01_baseline.json"
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"WM01_BASELINE_SAVED: {out_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
