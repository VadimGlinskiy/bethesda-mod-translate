"""Shared local path registry for Bethesda translation & QA skills.

Lives at ~/.config/bethesda-skills/paths.json (outside Git) so both skills
and all MCP clients immediately find existing installs without re-cloning.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1


def shared_paths_file() -> Path:
    return Path.home() / ".config" / "bethesda-skills" / "paths.json"


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def load_shared_paths(path: Path | None = None, *, strict: bool = False) -> dict[str, Any]:
    target = path or shared_paths_file()
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        if strict:
            raise ValueError(f"Corrupt or unreadable paths registry {target}: {exc}") from exc
        return {}
    if not isinstance(data, dict):
        if strict:
            raise ValueError(f"Paths registry must contain a JSON object: {target}")
        return {}
    return data


def update_shared_paths(updates: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    """Atomically merge non-None keys into paths.json, preserving sibling skill entries."""
    target = path or shared_paths_file()
    current = load_shared_paths(target, strict=True)
    current["schema_version"] = SCHEMA_VERSION
    for key, val in updates.items():
        if val is not None:
            current[key] = val
    _write_json_atomic(target, current)
    return current


def inspect_shared_paths(path: Path | None = None) -> dict[str, Any]:
    """Read-only summary of shared paths.json with live existence and corruption status."""
    target = path or shared_paths_file()
    exists = target.is_file()
    status = "missing"
    error: str | None = None
    entries: dict[str, Any] = {}
    if exists:
        try:
            entries = load_shared_paths(target, strict=True)
            status = "ok"
        except ValueError as exc:
            status = "corrupted"
            error = str(exc)
    modqa_repo = str(entries.get("modqa_repo") or "").strip()
    modqa_exe = str(entries.get("modqa_desktop_exe") or "").strip()
    result: dict[str, Any] = {
        "path": str(target),
        "exists": exists,
        "status": status,
        "entries": entries,
        "modqa_repo_exists": bool(modqa_repo and Path(modqa_repo).is_dir()),
        "modqa_desktop_exists": bool(modqa_exe and Path(modqa_exe).is_file()),
    }
    if error is not None:
        result["error"] = error
    return result
