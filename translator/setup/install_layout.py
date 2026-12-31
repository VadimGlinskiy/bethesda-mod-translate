"""SET-16: separate replaceable runtime from user data.

The translation state (work projects, glossaries, decisions, logs, the
known-workspace registry) must survive a runtime/EXE replacement or a
skill reinstall. In a source checkout everything stays repository-local
(the historical layout, no migration). An installed/portable runtime may
point user-writable data at ``%LOCALAPPDATA%\\BethesdaModTranslate`` or an
explicit ``BMT_DATA_DIR``.

This module never migrates, renames or deletes existing work folders; it
only resolves paths, records metadata (no game text) and groups discovered
candidates so the agent can ask the user to choose.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

APP_DIR_NAME = "BethesdaModTranslate"
REGISTRY_FILE = "known_workspaces.json"
INSTALL_INFO_FILE = "install.json"
REGISTRY_VERSION = 1

_SUFFIX_RE = re.compile(r"^(?P<base>.+?)_(?P<suffix>[0-9A-Fa-f]{6,16})$")


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def default_data_root(*, repo_root: Path, env: dict[str, str] | None = None, frozen: bool = False) -> Path:
    """Resolve the user-data root without changing source-checkout behaviour."""
    environ = os.environ if env is None else env
    override = (environ.get("BMT_DATA_DIR") or "").strip()
    if override:
        return Path(override).expanduser()
    if frozen or (environ.get("BMT_INSTALLED") or "").strip() == "1":
        local = (environ.get("LOCALAPPDATA") or "").strip()
        base = Path(local) if local else (Path.home() / "AppData" / "Local")
        return base / APP_DIR_NAME
    # Source run: keep all data inside the repository (current behaviour).
    return Path(repo_root).resolve()


@dataclass(frozen=True)
class InstallLayout:
    repo_root: Path
    runtime_root: Path
    data_root: Path
    work_root: Path
    config_dir: Path
    backups_dir: Path
    logs_dir: Path
    registry_path: Path
    install_info_path: Path

    def to_dict(self) -> dict[str, str]:
        return {k: str(v) for k, v in self.__dict__.items()}


def resolve_layout(
    *,
    repo_root: Path | str,
    runtime_root: Path | str | None = None,
    data_root: Path | str | None = None,
    env: dict[str, str] | None = None,
    frozen: bool = False,
) -> InstallLayout:
    repo = Path(repo_root).resolve()
    raw_data = Path(data_root).expanduser() if data_root else default_data_root(repo_root=repo, env=env, frozen=frozen)
    data = raw_data.resolve()
    # In source mode data_root == repo, so work stays at repo/work. In installed
    # mode data_root is the per-user app dir and work lives under it.
    work_root = data / "work"
    return InstallLayout(
        repo_root=repo,
        runtime_root=Path(runtime_root).resolve() if runtime_root else repo,
        data_root=data,
        work_root=work_root,
        config_dir=data / "config",
        backups_dir=data / "backups",
        logs_dir=data / "logs",
        registry_path=work_root / REGISTRY_FILE,
        install_info_path=data / INSTALL_INFO_FILE,
    )


class WorkspaceRegistry:
    """Append-only metadata index of known work directories (ids/paths only)."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"version": REGISTRY_VERSION, "workspaces": []}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # A corrupt registry must never block translation; start fresh but
            # keep the broken file for diagnosis.
            return {"version": REGISTRY_VERSION, "workspaces": []}
        if not isinstance(data, dict) or not isinstance(data.get("workspaces"), list):
            return {"version": REGISTRY_VERSION, "workspaces": []}
        return data

    @staticmethod
    def _key(work_dir: Path | str) -> str:
        return str(Path(work_dir).resolve()).rstrip("\\/").lower()

    def record(
        self,
        work_dir: Path | str,
        *,
        project_id: str = "",
        logical_mod_key: str = "",
        game: str = "",
        source_xml: str = "",
    ) -> dict[str, Any]:
        work = Path(work_dir).resolve()
        data = self._load()
        now = time.time()
        key = self._key(work)
        entry: dict[str, Any] | None = None
        for item in data["workspaces"]:
            if isinstance(item, dict) and item.get("path_key") == key:
                entry = item
                break
        if entry is None:
            entry = {
                "path": str(work),
                "path_key": key,
                "project_id": project_id,
                "logical_mod_key": logical_mod_key,
                "game": game,
                "source_xml": source_xml,
                "first_seen": now,
                "last_seen": now,
                "use_count": 1,
            }
            data["workspaces"].append(entry)
        else:
            entry["last_seen"] = now
            entry["use_count"] = int(entry.get("use_count") or 0) + 1
            for field, value in (
                ("project_id", project_id),
                ("logical_mod_key", logical_mod_key),
                ("game", game),
                ("source_xml", source_xml),
            ):
                if value:
                    entry[field] = value
        _write_json_atomic(self.path, data)
        return dict(entry)

    def list(self) -> list[dict[str, Any]]:
        return [dict(x) for x in self._load()["workspaces"] if isinstance(x, dict)]

    def find(self, logical_mod_key: str = "", project_id: str = "") -> list[dict[str, Any]]:
        key = (logical_mod_key or "").strip().lower()
        pid = (project_id or "").strip()
        out: list[dict[str, Any]] = []
        for item in self.list():
            if pid and item.get("project_id") == pid:
                out.append(item)
            elif key and key in str(item.get("logical_mod_key", "")).lower():
                out.append(item)
        return out


def parse_suffixed_name(folder_name: str) -> tuple[str, str] | None:
    """Return (base, suffix) for names like LondonWorldSpace_AC4EA662, else None."""
    match = _SUFFIX_RE.match(folder_name)
    if not match:
        return None
    return match.group("base"), match.group("suffix")


def group_work_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group inspect_project() results by logical mod key and flag suffix copies."""
    groups: dict[str, list[dict[str, Any]]] = {}
    meta: dict[str, dict[str, Any]] = {}
    for cand in candidates:
        work_dir = str(cand.get("work_dir") or "")
        folder = Path(work_dir).name
        parsed = parse_suffixed_name(folder)
        logical = str(cand.get("logical_mod_key") or "").strip()
        base = parsed[0] if parsed else folder
        key = (logical or base).lower()
        groups.setdefault(key, []).append(cand)
        meta.setdefault(key, {"base_name": logical or base})
        if parsed:
            meta[key].setdefault("suffixed_copies", []).append(
                {"work_dir": work_dir, "base": parsed[0], "suffix": parsed[1]}
            )

    result: list[dict[str, Any]] = []
    for key, items in groups.items():
        suffixed = meta[key].get("suffixed_copies", [])
        # Canonical preference: a folder whose name equals the logical key,
        # otherwise the non-suffixed folder, otherwise the shortest name.
        def rank(c: dict[str, Any]) -> tuple[int, int, str]:
            name = Path(str(c.get("work_dir") or "")).name
            is_plain = parse_suffixed_name(name) is None
            matches_key = name.lower() == key
            return (0 if matches_key else 1 if is_plain else 2, len(name), name)

        ordered = sorted(items, key=rank)
        canonical = ordered[0] if ordered else None
        result.append({
            "logical_mod_key": key,
            "base_name": meta[key]["base_name"],
            "count": len(items),
            "needs_choice": len(items) > 1,
            "has_suffixed_copy": bool(suffixed),
            "suffixed_copies": suffixed,
            "canonical_work_dir": str(canonical.get("work_dir")) if canonical else "",
            "candidates": [
                {
                    "work_dir": str(c.get("work_dir") or ""),
                    "project_id": c.get("project_id", ""),
                    "stage": c.get("stage", ""),
                    "game": c.get("game", ""),
                    "compatible": c.get("compatible", True),
                }
                for c in ordered
            ],
        })
    return sorted(result, key=lambda g: g["logical_mod_key"])


def discover_grouped(parent: Path | str, *, logical_mod_key: str = "") -> list[dict[str, Any]]:
    """Read-only discovery + grouping over a parent that may hold several work folders."""
    from translator.service import discover_candidates

    candidates = discover_candidates(parent, logical_mod_key=logical_mod_key)
    return group_work_candidates(candidates)
