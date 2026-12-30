#!/usr/bin/env python3
"""Unified CLI entry point for all 6 Bethesda game-mod translators (in-process).

Usage:
    python bethesda_translate.py --list-games
    python bethesda_translate.py --game skyrim --info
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

SKIP_FIELDS_BY_GAME: dict[str, list[list[str]]] = {
    "skyrim": [["INFO", "SCTX"], ["PERK", "SCTX"], ["QUST", "SCTX"], ["REFR", "SCTX"], ["SCPT", "SCTX"], ["TERM", "SCTX"]],
    "fallout4": [["INFO", "SCTX"], ["PERK", "SCTX"], ["QUST", "SCTX"], ["REFR", "SCTX"], ["SCPT", "SCTX"], ["TERM", "SCTX"]],
    "fallout3": [["INFO", "SCTX"], ["PERK", "SCTX"], ["QUST", "SCTX"], ["REFR", "SCTX"], ["SCPT", "SCTX"], ["TERM", "SCTX"]],
    "vegas": [["INFO", "SCTX"], ["PERK", "SCTX"], ["QUST", "SCTX"], ["REFR", "SCTX"], ["SCPT", "SCTX"], ["TERM", "SCTX"]],
    "oblivion": [["INFO", "SCTX"], ["QUST", "SCTX"], ["SCPT", "SCTX"], ["SCPT", "SCDA"]],
    "morrowind": [["INFO", "SCTX"], ["INFO", "BNAM"], ["INFO", "SCVR"]],
}

_GLYPH_MAP: dict[str, str] = {
    "skyrim": "ёЁ—–…",
    "fallout4": "",
    "fallout3": "«»",
    "vegas": "",
    "oblivion": "ёЁ«»—–…",
    "morrowind": "—–…",
}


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

    if args[0] == "--list-games":
        rows = []
        for gid, meta in config["games"].items():
            bdd_p = Path(meta["bdd_path"])
            arch_p = Path(meta.get("bdd_archive", "")) if meta.get("bdd_archive") else None
            bdd_ok = bdd_p.is_file() or (arch_p is not None and arch_p.is_file())
            rows.append({
                "game": gid,
                "label": meta["label"],
                "aliases": meta["aliases"],
                "encoding": meta["encoding"],
                "forbidden_glyphs": meta["forbidden_glyphs"],
                "qa_profile": meta["qa_profile"],
                "engine_mode": "unified-in-process",
                "bdd_exists": bdd_ok,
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
        db_path = bdd_override or os.environ.get("BDD_SOURCE", "") or meta["bdd_path"]
        payload = {"game": gid, **meta, "bdd_effective": db_path, "bdd_exists": Path(db_path).is_file(), "engine_mode": "unified-in-process"}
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
