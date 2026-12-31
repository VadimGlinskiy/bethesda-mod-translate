"""Unified read-only BDD readiness and health checks across all 6 games (SET-11)."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

# Canonical BDD statuses required by SET-11:
# ready | archive_available | indexing | missing | corrupted | profile_mismatch


def check_bdd_status(
    game_id: str,
    meta: dict[str, Any],
    *,
    bdd_override: str = "",
    probe_query: str = "",
) -> dict[str, Any]:
    """Inspect a game's BDD SQLite index and/or gzipped XML archive without mutating disk."""
    bdd_path_str = bdd_override or str(meta.get("bdd_path") or "")
    arch_path_str = str(meta.get("bdd_archive") or "")
    bdd_p = Path(bdd_path_str) if bdd_path_str else None
    arch_p = Path(arch_path_str) if arch_path_str else None

    if bdd_p is not None and bdd_p.is_file():
        tmp_sibling = bdd_p.with_name(bdd_p.name + ".tmp")
        if tmp_sibling.exists():
            return {
                "game": game_id,
                "status": "indexing",
                "bdd_path": str(bdd_p),
                "bdd_archive": str(arch_p) if arch_p else "",
                "row_count": None,
                "reason": "temp_index_file_present",
            }
        try:
            uri = f"file:{bdd_p.resolve().as_posix()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=5.0)
            try:
                cur = conn.cursor()
                cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='bdd'")
                if not cur.fetchone():
                    return {
                        "game": game_id,
                        "status": "corrupted",
                        "bdd_path": str(bdd_p),
                        "bdd_archive": str(arch_p) if arch_p else "",
                        "row_count": None,
                        "reason": "missing_bdd_table",
                    }
                cur.execute("PRAGMA table_info(bdd)")
                cols = {row[1] for row in cur.fetchall()}
                required_cols = {"orig_lower", "trad"}
                if not required_cols.issubset(cols):
                    return {
                        "game": game_id,
                        "status": "corrupted",
                        "bdd_path": str(bdd_p),
                        "bdd_archive": str(arch_p) if arch_p else "",
                        "row_count": None,
                        "reason": f"missing_columns:{','.join(sorted(required_cols - cols))}",
                    }
                cur.execute("SELECT COUNT(*) FROM bdd")
                row_count = int(cur.fetchone()[0])
                probe_status: str | None = None
                if probe_query:
                    cur.execute("SELECT 1 FROM bdd WHERE orig_lower = ? LIMIT 1", (probe_query.strip().lower(),))
                    probe_status = "matched" if cur.fetchone() else "no_matches"
                out: dict[str, Any] = {
                    "game": game_id,
                    "status": "ready" if row_count > 0 else "corrupted",
                    "bdd_path": str(bdd_p),
                    "bdd_archive": str(arch_p) if arch_p else "",
                    "row_count": row_count,
                    "metadata_verified": False,  # legacy indexes lack embedded game tag
                    "reason": "ok" if row_count > 0 else "empty_bdd_table",
                }
                if probe_status is not None:
                    out["probe_status"] = probe_status
                return out
            finally:
                conn.close()
        except sqlite3.Error as exc:
            return {
                "game": game_id,
                "status": "corrupted",
                "bdd_path": str(bdd_p),
                "bdd_archive": str(arch_p) if arch_p else "",
                "row_count": None,
                "reason": f"sqlite_error:{exc}",
            }

    if arch_p is not None and arch_p.is_file():
        return {
            "game": game_id,
            "status": "archive_available",
            "bdd_path": str(bdd_p) if bdd_p else "",
            "bdd_archive": str(arch_p),
            "row_count": None,
            "reason": "sqlite_not_indexed_yet_archive_ready",
        }

    return {
        "game": game_id,
        "status": "missing",
        "bdd_path": str(bdd_p) if bdd_p else "",
        "bdd_archive": str(arch_p) if arch_p else "",
        "row_count": None,
        "reason": "neither_sqlite_nor_archive_found",
    }


def check_all_bdds(profiles: dict[str, Any]) -> dict[str, dict[str, Any]]:
    games = profiles.get("games") or {}
    return {gid: check_bdd_status(gid, meta) for gid, meta in games.items()}
