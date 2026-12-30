#!/usr/bin/env python3
"""Unified CLI entry point for all 6 Bethesda game-mod translators.

Usage:
    python bethesda_translate.py --list-games
    python bethesda_translate.py --game skyrim --info
    python bethesda_translate.py --game fo4 start "<mod.xml>" --work "<work>"
    python bethesda_translate.py --game obl next-task --work "<work>" --pack-scenes --inline
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
PROFILES_PATH = ROOT / "games" / "profiles.json"


def load_profiles() -> dict[str, Any]:
    return json.loads(PROFILES_PATH.read_text(encoding="utf-8"))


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


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    config = load_profiles()

    if not args or args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0

    if args[0] == "--list-games":
        rows = []
        for gid, meta in config["games"].items():
            bdd_ok = Path(meta["bdd_path"]).is_file()
            tool_ok = (Path(meta["repo"]) / "eet_tool.py").is_file()
            rows.append({
                "game": gid,
                "label": meta["label"],
                "aliases": meta["aliases"],
                "encoding": meta["encoding"],
                "forbidden_glyphs": meta["forbidden_glyphs"],
                "qa_profile": meta["qa_profile"],
                "tool_exists": tool_ok,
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

    if rest == ["--info"] or (rest and rest[0] == "--info"):
        payload = {"game": gid, **meta, "bdd_exists": Path(meta["bdd_path"]).is_file()}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    repo = Path(meta["repo"])
    tool_py = repo / "eet_tool.py"
    if not tool_py.is_file():
        raise SystemExit(f"Engine not found for game '{gid}': {tool_py}")

    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    proc = subprocess.run([sys.executable, str(tool_py), *rest], cwd=str(repo), env=env)
    return int(proc.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
