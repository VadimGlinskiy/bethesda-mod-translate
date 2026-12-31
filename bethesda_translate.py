#!/usr/bin/env python3
"""Unified CLI entry point for all 6 Bethesda game-mod translators (in-process).

Usage:
    python bethesda_translate.py --list-games
    python bethesda_translate.py --game skyrim --info
    python bethesda_translate.py setup --list --json
    python bethesda_translate.py setup --agent codex --skill-only --json
    python bethesda_translate.py setup --agent opencode --allowed-root "D:\\Mods"
    python bethesda_translate.py doctor --agent opencode --json
    python bethesda_translate.py --game fo4 start "<mod.xml>" --work "<work>"
    python bethesda_translate.py --game obl next-task --work "<work>" --pack-scenes --inline
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
PROFILES_PATH = ROOT / "games" / "profiles.json"


def load_profiles() -> dict[str, Any]:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from translator.game_profiles import load_profiles_json
    return load_profiles_json(PROFILES_PATH)


def resolve_game(raw: str, config: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    needle = raw.strip().lower()
    games = config["games"]
    if needle in games:
        return needle, games[needle]
    for gid, meta in games.items():
        if needle in {a.lower() for a in meta.get("aliases", [])}:
            return gid, meta
    valid = ", ".join(sorted(games.keys()))
    raise SystemExit(f"Unknown --game '{raw}'. Valid games: {valid}")


def _configure_env(gid: str, meta: dict[str, Any], bdd_override: str = "") -> None:
    os.environ["BMT_GAME_ID"] = gid
    os.environ["BMT_GAME_LABEL"] = meta["label"]
    os.environ["BMT_CP1251"] = "1" if meta["encoding"].lower() == "cp1251" else "0"
    os.environ["BMT_SKIP_FIELDS"] = json.dumps(SKIP_FIELDS_BY_GAME.get(gid, []))
    db_path = bdd_override or os.environ.get("BDD_SOURCE", "") or meta["bdd_path"]
    os.environ["BMT_DB_PATH"] = db_path


def _apply_forbidden_glyphs(gid: str) -> None:
    chars = set(_GLYPH_MAP.get(gid, ""))
    try:
        from translator import text_utils
        if hasattr(text_utils, "FORBIDDEN_GLYPHS"):
            text_utils.FORBIDDEN_GLYPHS = chars
    except Exception:
        pass


def _force_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    _force_utf8_stdio()
    args = list(sys.argv[1:] if argv is None else argv)
    config = load_profiles()

    if not args or args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0

    if args[0] == "worker" and ("--stdio" in args[1:] or len(args) == 1):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from translator.worker import WorkerServer
        return WorkerServer(profiles=config).run()

    if args[0] == "mcp" and ("--stdio" in args[1:] or len(args) == 1):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from translator.mcp_server import McpStdioServer
        roots: list[Path] = []
        i = 1
        while i < len(args):
            if args[i] == "--allowed-root" and i + 1 < len(args):
                roots.append(Path(args[i + 1]))
                i += 2
                continue
            if args[i].startswith("--allowed-root="):
                roots.append(Path(args[i].split("=", 1)[1]))
            i += 1
        default_work = ROOT / "work"
        if roots:
            extra_roots = [default_work]
            if ROOT.name == "bethesda-translate" and ROOT.parent.name == "dist":
                extra_roots.append(ROOT.parents[1] / "work")
            for er in extra_roots:
                if er not in roots:
                    roots.append(er)
        return McpStdioServer(profiles=config, allowed_roots=roots).run()

    if args[0] == "setup":
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from translator.setup import detect_clients, run_setup
        sub = args[1:]
        want_json = "--json" in sub
        if "--list" in sub:
            det = detect_clients()
            if want_json:
                print(json.dumps(det, ensure_ascii=False, indent=2))
            else:
                for row in det["clients"]:
                    print(f"{row['id']:12s} {row['state']:22s} config={row['config_path']} skill={row['skill_installed']}")
            return 0
        agents: list[str] = []
        allowed_roots: list[str] = []
        all_installed = "--all" in sub
        dry_run = "--dry-run" in sub
        no_probe = "--no-probe" in sub
        do_repair = "--repair" in sub
        do_remove = "--remove" in sub
        do_upgrade = "--upgrade" in sub
        skill_only = "--skill-only" in sub
        if skill_only and (do_repair or do_remove or do_upgrade):
            message = "--skill-only cannot be combined with --repair, --remove or --upgrade"
            print(json.dumps({"ok": False, "error": {"code": "invalid_options", "message": message}}) if want_json else message)
            return 2
        candidate: str | None = None
        explicit_runtime: str | None = None
        i = 0
        while i < len(sub):
            tok = sub[i]
            if tok == "--agent" and i + 1 < len(sub):
                agents.append(sub[i + 1])
                i += 2
                continue
            if tok.startswith("--agent="):
                agents.append(tok.split("=", 1)[1])
            elif tok == "--agents" and i + 1 < len(sub):
                agents.extend(x.strip() for x in sub[i + 1].split(",") if x.strip())
                i += 2
                continue
            elif tok.startswith("--agents="):
                agents.extend(x.strip() for x in tok.split("=", 1)[1].split(",") if x.strip())
            elif tok == "--allowed-root" and i + 1 < len(sub):
                allowed_roots.append(sub[i + 1])
                i += 2
                continue
            elif tok.startswith("--allowed-root="):
                allowed_roots.append(tok.split("=", 1)[1])
            elif tok == "--runtime" and i + 1 < len(sub):
                explicit_runtime = sub[i + 1]
                i += 2
                continue
            elif tok.startswith("--runtime="):
                explicit_runtime = tok.split("=", 1)[1]
            elif tok == "--candidate" and i + 1 < len(sub):
                candidate = sub[i + 1]
                i += 2
                continue
            elif tok.startswith("--candidate="):
                candidate = tok.split("=", 1)[1]
            i += 1
        common = dict(
            profiles=config,
            agents=agents or None,
            all_installed=all_installed,
            allowed_roots=allowed_roots or None,
            dry_run=dry_run,
            explicit_runtime=explicit_runtime,
        )
        if do_remove:
            from translator.setup.lifecycle import run_remove
            res = run_remove(
                ROOT,
                agents=agents or None,
                all_installed=all_installed,
                dry_run=dry_run,
            )
        elif do_repair:
            from translator.setup.lifecycle import run_repair
            res = run_repair(ROOT, verify_stdio=not no_probe, **common)
        elif do_upgrade:
            from translator.setup.lifecycle import run_upgrade
            res = run_upgrade(ROOT, candidate=candidate, verify_stdio=not no_probe, **common)
        else:
            res = run_setup(ROOT, skill_only=skill_only, verify_stdio=not no_probe, **common)
        if not do_remove and not dry_run and res.get("ok"):
            try:
                from translator.setup.paths_registry import update_shared_paths
                updates: dict[str, Any] = {
                    "bmt_repo": str(ROOT.resolve()),
                    "bmt_work_dir": str((ROOT / "work").resolve()),
                }
                if allowed_roots:
                    updates["xml_roots"] = [str(Path(r).resolve()) for r in allowed_roots]
                update_shared_paths(updates)
            except Exception:
                pass
        if want_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            for cid, info in (res.get("clients") or {}).items():
                print(f"[{cid}] status={info.get('status')} config={info.get('config_path')}")
                if info.get("next_step"):
                    print(f"  next: {info['next_step']}")
                for label, fragment in info.get("mcp_configs", {}).items():
                    print(f"  {label}:")
                    print(fragment if isinstance(fragment, str) else json.dumps(fragment, ensure_ascii=False, indent=2))
            if not res.get("ok") and res.get("error"):
                print(f"error: {res['error']['code']}: {res['error']['message']}")
        return 0 if res.get("ok") else 1

    if args[0] == "doctor":
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from translator.setup import run_doctor
        sub = args[1:]
        want_json = "--json" in sub
        no_probe = "--no-probe" in sub
        agent: str | None = None
        i = 0
        while i < len(sub):
            if sub[i] == "--agent" and i + 1 < len(sub):
                agent = sub[i + 1]
                i += 2
                continue
            if sub[i].startswith("--agent="):
                agent = sub[i].split("=", 1)[1]
            i += 1
        res = run_doctor(ROOT, profiles=config, agent=agent, verify_stdio=not no_probe)
        if want_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"runtime: {res['runtime']['status']} ({res['runtime']['executable']})")
            if res.get("server_probe"):
                sp = res["server_probe"]
                print(f"mcp_probe: {sp.get('status')} tools={sp.get('tool_count')}")
            for cid, info in (res.get("clients") or {}).items():
                print(f"[{cid}] {info['status']} skill={info['skill']['status']} registered={info['mcp_registered']}")
            for gid, b in (res.get("bdd") or {}).items():
                print(f"bdd.{gid}: {b['status']} rows={b.get('row_count')}")
        return 0 if res.get("ok") else 1

    if args[0] == "work-discover":
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from translator.setup.install_layout import discover_grouped

        rest = args[1:]
        root_dir = ""
        mod_key = ""
        i = 0
        while i < len(rest):
            tok = rest[i]
            if tok in ("--root", "--dir") and i + 1 < len(rest):
                root_dir = rest[i + 1]
                i += 2
                continue
            if tok.startswith("--root="):
                root_dir = tok.split("=", 1)[1]
            elif tok == "--mod-key" and i + 1 < len(rest):
                mod_key = rest[i + 1]
                i += 2
                continue
            elif tok.startswith("--mod-key="):
                mod_key = tok.split("=", 1)[1]
            i += 1
        if not root_dir:
            raise SystemExit("work-discover requires --root <parent_dir>")
        groups = discover_grouped(root_dir, logical_mod_key=mod_key)
        print(json.dumps({"root": root_dir, "groups": groups}, ensure_ascii=False, indent=2))
        return 0

    if args[0] == "--list-games":
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from translator.setup.bdd_check import check_bdd_status
        rows = []
        for gid, meta in config["games"].items():
            bdd_info = check_bdd_status(gid, meta)
            bdd_ok = bdd_info["status"] in ("ready", "archive_available")
            rows.append({
                "game": gid,
                "label": meta["label"],
                "aliases": meta["aliases"],
                "encoding": meta["encoding"],
                "forbidden_glyphs": meta["forbidden_glyphs"],
                "qa_profile": meta["qa_profile"],
                "engine_mode": "unified-in-process",
                "bdd_exists": bdd_ok,
                "bdd_status": bdd_info["status"],
            })
        print(json.dumps({"games": rows, "qa_desktop_exe": config["qa_desktop_exe"]}, ensure_ascii=False, indent=2))
        return 0

    if args[0] == "--game":
        if len(args) < 2:
            raise SystemExit("Missing value after --game")
        raw_game = args[1]
        rest = args[2:]
    elif args[0].startswith("--game="):
        raw_game = args[0].split("=", 1)[1]
        rest = args[1:]
    else:
        raise SystemExit("First argument must be --game <id>, --list-games, or --help.")

    gid, meta = resolve_game(raw_game, config)

    # Extract optional top-level --bdd override before forwarding
    bdd_override = ""
    cleaned: list[str] = []
    i = 0
    while i < len(rest):
        if rest[i] == "--bdd" and i + 1 < len(rest):
            bdd_override = rest[i + 1]
            i += 2
            continue
        if rest[i].startswith("--bdd="):
            bdd_override = rest[i].split("=", 1)[1]
            i += 1
            continue
        cleaned.append(rest[i])
        i += 1

    if cleaned == ["--info"] or (cleaned and cleaned[0] == "--info"):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from translator.setup.bdd_check import check_bdd_status
        db_path = bdd_override or os.environ.get("BDD_SOURCE", "") or meta["bdd_path"]
        bdd_info = check_bdd_status(gid, meta, bdd_override=db_path)
        bdd_ok = bdd_info["status"] in ("ready", "archive_available")
        payload = {
            "game": gid,
            **meta,
            "bdd_effective": db_path,
            "bdd_exists": bdd_ok,
            "bdd_status": bdd_info["status"],
            "engine_mode": "unified-in-process",
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from translator.game_profiles import apply_game_profile
    prof = apply_game_profile(gid, profiles=config, bdd_override=bdd_override)
    from translator import eet_tool_impl

    old_argv = sys.argv
    try:
        sys.argv = [f"bethesda-translate --game {prof.game_id}", *cleaned]
        res = eet_tool_impl.main()
        return int(res or 0)
    finally:
        sys.argv = old_argv


if __name__ == "__main__":
    raise SystemExit(main())
