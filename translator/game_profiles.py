"""Canonical game profile resolution and dynamic runtime application (BMT-01, BMT-02, BMT-08)."""
from __future__ import annotations

import json
import os
import sys
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

_PROFILE_LOCK = threading.RLock()

ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
PROFILES_PATH = ROOT / "games" / "profiles.json"

def _load_profile_tables() -> tuple[dict[str, set[tuple[str, str]]], dict[str, frozenset[str]]]:
    cfg = json.loads(PROFILES_PATH.read_text(encoding="utf-8"))
    skip_map: dict[str, set[tuple[str, str]]] = {}
    glyph_map: dict[str, frozenset[str]] = {}
    for gid, meta in (cfg.get("games") or {}).items():
        if not isinstance(meta, dict):
            continue
        skip_map[gid] = {
            (str(pair[0]), str(pair[1]))
            for pair in (meta.get("skip_fields") or ())
            if isinstance(pair, (list, tuple)) and len(pair) == 2
        }
        glyph_map[gid] = frozenset(str(meta.get("forbidden_glyph_chars") or ""))
    return skip_map, glyph_map


SKIP_FIELDS_BY_GAME, FORBIDDEN_GLYPHS_BY_GAME = _load_profile_tables()


@dataclass(frozen=True)
class GameProfile:
    game_id: str
    label: str
    encoding: str
    cp1251: bool
    forbidden_glyphs: frozenset[str]
    skip_fields: frozenset[tuple[str, str]]
    bdd_path: str
    qa_profile: str
    aliases: tuple[str, ...] = ()
    bdd_archive: str = ""


def _repo_root() -> Path:
    if ROOT.name == "bethesda-translate" and ROOT.parent.name == "dist":
        return ROOT.parents[1]
    return ROOT


def _resolve_rel(raw: Any, base: Path) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    p = Path(s)
    if p.is_absolute():
        return str(p)
    cand = (base / p).resolve()
    if not cand.exists() and (ROOT / p).exists():
        return str((ROOT / p).resolve())
    return str(cand)


def load_profiles_json(path: Path | None = None) -> dict[str, Any]:
    target = path if path is not None else PROFILES_PATH
    cfg = json.loads(target.read_text(encoding="utf-8"))
    base = _repo_root()
    for top_key in ("qa_repo", "qa_desktop_exe"):
        if top_key in cfg:
            cfg[top_key] = _resolve_rel(cfg[top_key], base)
    for meta in (cfg.get("games") or {}).values():
        if isinstance(meta, dict):
            for key in ("bdd_path", "bdd_archive", "repo"):
                if key in meta:
                    meta[key] = _resolve_rel(meta[key], base)
    return cfg


def canonicalize_game_id(raw: str, *, profiles: dict[str, Any] | None = None) -> str:
    """Resolve a canonical game ID or alias; raise ValueError for unknown/empty IDs."""
    cfg = profiles if profiles is not None else load_profiles_json()
    games = cfg.get("games") or {}
    needle = str(raw or "").strip().lower()
    if not needle:
        valid = ", ".join(sorted(games.keys()))
        raise ValueError(f"Game profile is required. Valid games: {valid}")
    if needle in games:
        return needle
    for gid, meta in games.items():
        if needle in {str(a).strip().lower() for a in (meta.get("aliases") or ())}:
            return gid
    valid = ", ".join(sorted(games.keys()))
    raise ValueError(f"Unknown game profile '{raw}'. Valid games: {valid}")


def build_game_profile(
    raw_game: str,
    *,
    profiles: dict[str, Any] | None = None,
    bdd_override: str = "",
) -> GameProfile:
    cfg = profiles if profiles is not None else load_profiles_json()
    gid = canonicalize_game_id(raw_game, profiles=cfg)
    meta = cfg["games"][gid]
    enc = str(meta.get("encoding") or "utf-8").lower()
    bdd = bdd_override or os.environ.get("BDD_SOURCE", "") or str(meta.get("bdd_path") or "")
    if "forbidden_glyph_chars" in meta:
        glyphs = frozenset(str(meta.get("forbidden_glyph_chars") or ""))
    else:
        glyphs = FORBIDDEN_GLYPHS_BY_GAME.get(gid, frozenset())
    if "skip_fields" in meta:
        skip_fields = frozenset(
            (str(pair[0]), str(pair[1]))
            for pair in (meta.get("skip_fields") or ())
            if isinstance(pair, (list, tuple)) and len(pair) == 2
        )
    else:
        skip_fields = frozenset(SKIP_FIELDS_BY_GAME.get(gid, set()))
    return GameProfile(
        game_id=gid,
        label=str(meta.get("label") or gid),
        encoding=enc,
        cp1251=(enc == "cp1251"),
        forbidden_glyphs=glyphs,
        skip_fields=skip_fields,
        bdd_path=bdd,
        qa_profile=str(meta.get("qa_profile") or gid),
        aliases=tuple(str(a) for a in (meta.get("aliases") or ())),
        bdd_archive=str(meta.get("bdd_archive") or ""),
    )


def apply_game_profile(
    raw_game: str,
    *,
    profiles: dict[str, Any] | None = None,
    bdd_override: str = "",
) -> GameProfile:
    """Apply resolved GameProfile to env, text_utils, and eet_tool_impl on every operation."""
    prof = build_game_profile(raw_game, profiles=profiles, bdd_override=bdd_override)
    os.environ["BMT_GAME_ID"] = prof.game_id
    os.environ["BMT_GAME_TITLE"] = prof.label
    os.environ["BMT_GAME_LABEL"] = prof.label
    os.environ["BMT_CP1251"] = "1" if prof.cp1251 else "0"
    os.environ["BMT_SKIP_FIELDS"] = json.dumps([list(pair) for pair in sorted(prof.skip_fields)])
    os.environ["BMT_DB_PATH"] = prof.bdd_path
    if prof.bdd_archive:
        os.environ["BMT_BDD_FILE_NAME"] = Path(prof.bdd_archive).name
        if not os.environ.get("BDD_SOURCE") and not Path(prof.bdd_path).is_file():
            os.environ["BDD_SOURCE"] = prof.bdd_archive

    # Update live module globals if already imported (fixes BMT-01 when switching games in one PID).
    from translator import text_utils
    if hasattr(text_utils, "FORBIDDEN_GLYPHS"):
        text_utils.FORBIDDEN_GLYPHS = set(prof.forbidden_glyphs)

    if "translator.eet_tool_impl" in sys.modules:
        tool = sys.modules["translator.eet_tool_impl"]
        tool.GAME_ID = prof.game_id
        tool.GAME_TITLE = prof.label
        tool.GAME_LABEL = prof.label
        tool.CP1251 = prof.cp1251
        tool.CHECK_CP1251 = prof.cp1251
        tool.SKIP_FIELDS = set(prof.skip_fields)
        tool.DEFAULT_DB = Path(prof.bdd_path) if prof.bdd_path else (tool.REPO_DIR / "data" / "bdd.sqlite")
        if hasattr(tool, "FORBIDDEN_GLYPHS"):
            tool.FORBIDDEN_GLYPHS = set(prof.forbidden_glyphs)

    return prof


@contextmanager
def scoped_game_profile(
    profile_or_game: GameProfile | str,
    *,
    profiles: dict[str, Any] | None = None,
    bdd_override: str = "",
) -> Iterator[GameProfile]:
    """Temporarily apply a GameProfile and restore prior env/module globals on exit (BMT-08)."""
    env_keys = (
        "BMT_GAME_ID",
        "BMT_GAME_TITLE",
        "BMT_GAME_LABEL",
        "BMT_CP1251",
        "BMT_SKIP_FIELDS",
        "BMT_DB_PATH",
        "BMT_BDD_FILE_NAME",
        "BDD_SOURCE",
    )
    with _PROFILE_LOCK:
        old_env = {k: os.environ.get(k) for k in env_keys}
        from translator import text_utils
        old_tu_glyphs = set(text_utils.FORBIDDEN_GLYPHS) if hasattr(text_utils, "FORBIDDEN_GLYPHS") else None

        old_tool_state: dict[str, Any] | None = None
        if "translator.eet_tool_impl" in sys.modules:
            tool = sys.modules["translator.eet_tool_impl"]
            old_tool_state = {
                "GAME_ID": getattr(tool, "GAME_ID", None),
                "GAME_TITLE": getattr(tool, "GAME_TITLE", None),
                "GAME_LABEL": getattr(tool, "GAME_LABEL", None),
                "CP1251": getattr(tool, "CP1251", None),
                "CHECK_CP1251": getattr(tool, "CHECK_CP1251", None),
                "SKIP_FIELDS": set(getattr(tool, "SKIP_FIELDS", set())),
                "DEFAULT_DB": getattr(tool, "DEFAULT_DB", None),
                "FORBIDDEN_GLYPHS": set(getattr(tool, "FORBIDDEN_GLYPHS", set())) if hasattr(tool, "FORBIDDEN_GLYPHS") else None,
            }

        try:
            raw = profile_or_game.game_id if isinstance(profile_or_game, GameProfile) else profile_or_game
            bdd = profile_or_game.bdd_path if isinstance(profile_or_game, GameProfile) and not bdd_override else bdd_override
            prof = apply_game_profile(raw, profiles=profiles, bdd_override=bdd)
            yield prof
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            if old_tu_glyphs is not None:
                text_utils.FORBIDDEN_GLYPHS = old_tu_glyphs
            if old_tool_state is not None and "translator.eet_tool_impl" in sys.modules:
                tool = sys.modules["translator.eet_tool_impl"]
                for k, v in old_tool_state.items():
                    if k == "FORBIDDEN_GLYPHS" and v is None:
                        continue
                    if hasattr(tool, k):
                        setattr(tool, k, v)
