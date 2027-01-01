"""Read-only discovery of the latest translation work revision for a source."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from translator.mod_update import logical_mod_stem


def _read_json(path: Path) -> dict[str, Any] | None:
    if path.is_symlink():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    return value if isinstance(value, dict) else None


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _canonical_game(value: object) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        from translator.game_profiles import canonicalize_game_id

        return canonicalize_game_id(raw)
    except ValueError:
        return raw.casefold()


def _revision_index(folder_name: str, logical_key: str) -> int | None:
    name = folder_name.casefold()
    key = logical_key.casefold()
    if name == key:
        return 1
    match = re.fullmatch(re.escape(key) + r"_v([1-9][0-9]*)", name)
    if match:
        return int(match.group(1))
    if re.fullmatch(re.escape(key) + r"_[0-9a-f]{8}", name):
        return 0
    return None


def _work_metadata(work_dir: Path, source_kind: str) -> dict[str, Any] | None:
    manifest = _read_json(work_dir / "manifest.json")
    manifest = manifest or {}
    plugin_meta_path = work_dir / "state" / "plugin" / "project.json"
    plugin_meta = _read_json(plugin_meta_path) if plugin_meta_path.is_file() else None
    plugin_update_request = _read_json(work_dir / "state" / "plugin" / "update-request.json") or {}
    xml_update_request = _read_json(work_dir / "state" / "update_request.json") or {}
    if not manifest and plugin_meta is None and not plugin_update_request and not xml_update_request:
        return None
    is_plugin = plugin_meta is not None or bool(plugin_update_request)
    actual_kind = "plugin" if is_plugin else "xml"
    if actual_kind != source_kind:
        return None

    if is_plugin:
        plugin_meta = plugin_meta or {}
        source_path = str(
            plugin_meta.get("source_plugin_path")
            or plugin_update_request.get("new_plugin_path")
            or ""
        )
        logical_key = str(plugin_update_request.get("logical_mod_key") or "")
        if not logical_key and source_path:
            logical_key = logical_mod_stem(source_path)
        source_sha256 = str(
            plugin_meta.get("source_sha256")
            or plugin_update_request.get("new_source_sha256")
            or ""
        )
        game = _canonical_game(
            plugin_meta.get("game") or plugin_update_request.get("game") or manifest.get("game")
        )
        update = plugin_meta.get("update") if isinstance(plugin_meta.get("update"), dict) else {}
        parent_work = str(update.get("previous_work") or plugin_update_request.get("previous_work") or "")
        update_state = "complete" if update else ("pending" if plugin_update_request else "standalone")
    else:
        source_path = str(manifest.get("mod_xml") or xml_update_request.get("new_source_path") or "")
        logical_key = str(
            manifest.get("logical_mod_key")
            or xml_update_request.get("logical_mod_key")
            or (logical_mod_stem(source_path) if source_path else "")
        )
        source_sha256 = str(
            manifest.get("source_xml_sha256") or xml_update_request.get("new_source_xml_sha256") or ""
        )
        game = _canonical_game(manifest.get("game") or xml_update_request.get("game"))
        report = _read_json(work_dir / "update_report.json") or {}
        previous = report.get("previous") if isinstance(report.get("previous"), dict) else {}
        parent_work = str(previous.get("previous_work") or xml_update_request.get("previous_work") or "")
        backup_path = work_dir / "orig_backup.xml"
        if not source_sha256 and backup_path.is_file() and not backup_path.is_symlink():
            source_sha256 = _sha256_file(backup_path)
        update_state = "complete" if report else ("pending" if xml_update_request else "standalone")

    if not logical_key:
        return None
    return {
        "work_dir": str(work_dir.resolve()),
        "kind": actual_kind,
        "game": game,
        "logical_mod_key": logical_key,
        "source_path": source_path,
        "source_sha256": source_sha256,
        "parent_work": str(Path(parent_work).resolve()) if parent_work else "",
        "revision_index": _revision_index(work_dir.name, logical_key),
        "update_state": update_state,
    }


def _lineage_depth(candidate: dict[str, Any], by_path: dict[str, dict[str, Any]]) -> int:
    depth = 1
    current = candidate
    seen = {str(candidate["work_dir"]).casefold()}
    while True:
        parent = str(current.get("parent_work") or "").casefold()
        if not parent or parent in seen:
            return depth
        seen.add(parent)
        parent_candidate = by_path.get(parent)
        if parent_candidate is None:
            return depth + 1
        depth += 1
        current = parent_candidate


def discover_latest_work_revision(
    work_root: str | Path,
    source_path: str | Path,
    *,
    game: str,
    source_kind: str,
) -> dict[str, Any]:
    """Find the newest same-mod work revision without changing project files.

    Explicit `_vN` work names are ordered numerically. Recorded update ancestry
    breaks ties. If equally recent candidates remain, the result is ambiguous.
    """
    root = Path(work_root).expanduser().resolve()
    source = Path(source_path).expanduser().resolve()
    kind = str(source_kind or "").strip().casefold()
    if kind not in {"xml", "plugin"}:
        raise ValueError("source_kind must be 'xml' or 'plugin'")
    if not source.is_file():
        raise ValueError(f"source file does not exist: {source}")
    logical_key = logical_mod_stem(source)
    canonical_game = _canonical_game(game)
    if not canonical_game:
        raise ValueError("game is required")
    source_sha256 = _sha256_file(source)

    candidates: list[dict[str, Any]] = []
    if root.is_dir():
        for child in root.iterdir():
            if child.is_symlink() or not child.is_dir():
                continue
            if not (
                (child / "manifest.json").is_file()
                or (child / "state" / "plugin" / "project.json").is_file()
                or (child / "state" / "update_request.json").is_file()
                or (child / "state" / "plugin" / "update-request.json").is_file()
            ):
                continue
            candidate = _work_metadata(child, kind)
            if candidate is None:
                continue
            if (
                str(candidate["logical_mod_key"]).casefold() == logical_key.casefold()
                and str(candidate["game"]).casefold() == canonical_game.casefold()
            ):
                candidates.append(candidate)

    candidates.sort(
        key=lambda item: (
            item["revision_index"] if isinstance(item.get("revision_index"), int) else -1,
            str(item["work_dir"]).casefold(),
        ),
        reverse=True,
    )
    result: dict[str, Any] = {
        "status": "not_found" if not candidates else "ambiguous",
        "work_root": str(root),
        "source_path": str(source),
        "source_kind": kind,
        "game": canonical_game,
        "logical_mod_key": logical_key,
        "source_sha256": source_sha256,
        "selected_work_dir": "",
        "selection_basis": "",
        "source_matches_selected": False,
        "candidates": candidates,
    }
    if not candidates:
        return result
    exact_source_matches = [
        item for item in candidates
        if item.get("source_sha256") and item["source_sha256"] == source_sha256
    ]
    selection_candidates = exact_source_matches or candidates
    if len(selection_candidates) == 1:
        selected = selection_candidates[0]
        basis = "exact_source_hash" if exact_source_matches else "only_matching_project"
    else:
        by_path = {str(item["work_dir"]).casefold(): item for item in selection_candidates}
        depths = {
            str(item["work_dir"]): _lineage_depth(item, by_path)
            for item in selection_candidates
        }
        max_depth = max(depths.values())
        depth_winners = [
            item for item in selection_candidates
            if depths[str(item["work_dir"])] == max_depth
        ]
        if max_depth > 1 and len(depth_winners) == 1:
            selected = depth_winners[0]
            basis = "exact_source_hash" if exact_source_matches else "recorded_update_chain"
        else:
            indexed = [
                item for item in selection_candidates
                if isinstance(item.get("revision_index"), int)
            ]
            if len(indexed) == len(candidates):
                max_revision = max(int(item["revision_index"]) for item in indexed)
                revision_winners = [item for item in indexed if item["revision_index"] == max_revision]
            else:
                revision_winners = []
            if len(revision_winners) == 1:
                selected = revision_winners[0]
                basis = "exact_source_hash" if exact_source_matches else "numeric_revision_suffix"
            elif len(depth_winners) == 1 and max_depth > 1:
                selected = depth_winners[0]
                basis = "exact_source_hash" if exact_source_matches else "only_update_chain_leaf"
            else:
                return result

    result["status"] = "found"
    result["selected_work_dir"] = str(selected["work_dir"])
    result["selection_basis"] = basis
    result["source_matches_selected"] = bool(
        selected.get("source_sha256") and selected["source_sha256"] == source_sha256
    )
    result["selected"] = selected
    if result["source_matches_selected"] and selected.get("update_state") == "pending" and selected.get("parent_work"):
        result["status"] = "resume_update"
        result["previous_work"] = selected["parent_work"]
        result["target_work_dir"] = selected["work_dir"]
    elif result["source_matches_selected"]:
        result["status"] = "resume_project"
        result["resume_work_dir"] = selected["work_dir"]
    else:
        result["status"] = "previous_project"
        result["previous_work"] = selected["work_dir"]
    return result
