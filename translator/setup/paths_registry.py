"""Shared local path registry for Bethesda translation & QA skills.

Lives at ~/.config/bethesda-skills/paths.json (outside Git) so both skills
and all MCP clients immediately find existing installs without re-cloning.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1


def shared_paths_file() -> Path:
    return Path.home() / ".config" / "bethesda-skills" / "paths.json"


def load_shared_paths(path: Path | None = None) -> dict[str, Any]:
    target = path or shared_paths_file()
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def update_shared_paths(updates: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    """Merge non-None keys into paths.json, preserving sibling skill entries."""
    target = path or shared_paths_file()
    current = load_shared_paths(target)
    current["schema_version"] = SCHEMA_VERSION
    for key, val in updates.items():
        if val is not None:
            current[key] = val
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return current
