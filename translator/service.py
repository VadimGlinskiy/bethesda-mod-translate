"""Read-only project discovery, safe opening, and session context (WM-02).

Provides direct Python-callable operations shared by CLI, future worker --stdio (WM-03),
and MCP (WM-07) without scraping CLI stdout or duplicating business logic.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


from translator.game_profiles import GameProfile, build_game_profile, canonicalize_game_id


_SHA256_CACHE: dict[tuple[str, int, int], str] = {}
_SHA256_CACHE_MAX = 128


def _sha256_file(path: Path) -> str:
    try:
        st = path.stat()
        key = (str(path.resolve()), st.st_mtime_ns, st.st_size)
        hit = _SHA256_CACHE.get(key)
        if hit is not None:
            return hit
    except OSError:
        key = None
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    digest = h.hexdigest()
    if key is not None:
        if len(_SHA256_CACHE) >= _SHA256_CACHE_MAX:
            _SHA256_CACHE.clear()
        _SHA256_CACHE[key] = digest
    return digest


def _normalize_sha(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    return s[7:] if s.startswith("sha256:") else s


def _read_manifest_ro(work_dir: Path) -> tuple[dict[str, Any] | None, str]:
    mf = work_dir / "manifest.json"
    if not mf.is_file():
        return None, ""
    try:
        data = json.loads(mf.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None, "manifest.json is not a JSON object"
        return data, ""
    except (OSError, ValueError) as exc:
        return None, f"invalid manifest.json: {exc}"


def _read_sqlite_meta_ro(work_dir: Path) -> dict[str, Any]:
    db = work_dir / "state" / "project.sqlite"
    if not db.is_file():
        return {"exists": False}
    info: dict[str, Any] = {"exists": True, "schema_version": None, "project_id": "", "open_tasks": None}
    uri = db.resolve().as_uri() + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "schema_version" in tables:
                row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
                info["schema_version"] = row[0] if row else None
            if "meta" in tables:
                rows = conn.execute("SELECT key, value FROM meta").fetchall()
                meta = {str(k): str(v) for k, v in rows}
                info["project_id"] = meta.get("project_id", "")
                info["logical_mod_key"] = meta.get("logical_mod_key", "")
                info["game"] = meta.get("game", "")
            elif "project_meta" in tables:
                rows = conn.execute("SELECT key, value FROM project_meta").fetchall()
                meta = {str(k): str(v) for k, v in rows}
                info["project_id"] = meta.get("project_id", "")
                info["logical_mod_key"] = meta.get("logical_mod_key", "")
                info["game"] = meta.get("game", "")
            if "tasks" in tables:
                row = conn.execute("SELECT COUNT(*) FROM tasks WHERE status='open'").fetchone()
                info["open_tasks"] = int(row[0]) if row else 0
                row_p = conn.execute("SELECT COUNT(*) FROM tasks WHERE status='partial'").fetchone()
                info["partial_tasks"] = int(row_p[0]) if row_p else 0
                row_e = conn.execute("SELECT COUNT(*) FROM tasks WHERE status='expired'").fetchone()
                info["expired_tasks"] = int(row_e[0]) if row_e else 0
            if "records" in tables:
                row_v = conn.execute("SELECT COUNT(*) FROM records WHERE status='validated'").fetchone()
                info["validated_records"] = int(row_v[0]) if row_v else 0
                row_r = conn.execute("SELECT COUNT(*) FROM records WHERE status='review'").fetchone()
                info["review_records"] = int(row_r[0]) if row_r else 0
                chunk_rows = conn.execute("SELECT chunk, status, COUNT(*) FROM records GROUP BY chunk, status").fetchall()
                info["chunk_status_counts"] = [(str(r[0] or ""), str(r[1] or ""), int(r[2])) for r in chunk_rows]
        finally:
            conn.close()
    except sqlite3.Error as exc:
        info["error"] = str(exc)
    return info


@dataclass
class ProjectSession:
    session_id: str
    generation: int
    game: str
    work_dir: Path
    project_id: str
    source_xml_sha256: str
    read_only: bool = True
    document_revision: int = 0
    active: bool = True
    profile: GameProfile | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    only_scope: tuple[str, ...] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "generation": self.generation,
            "game": self.game,
            "work_dir": str(self.work_dir),
            "project_id": self.project_id,
            "source_xml_sha256": self.source_xml_sha256,
            "read_only": self.read_only,
            "document_revision": self.document_revision,
            "active": self.active,
            "encoding": self.profile.encoding if self.profile is not None else "",
            "qa_profile": self.profile.qa_profile if self.profile is not None else "",
            "only_scope": list(self.only_scope) if self.only_scope is not None else None,
        }


def inspect_project(
    work_dir: str | Path,
    *,
    xml_path: str | Path | None = None,
    game: str = "",
) -> dict[str, Any]:
    """Strictly read-only inspection of an existing or candidate work directory (WM-02.02).

    Never creates directories, never runs SQLite migrations, and never modifies files.
    """
    wd = Path(work_dir)
    if not wd.exists():
        return {
            "exists": False,
            "compatible": True,
            "work_dir": str(wd),
            "game": game,
            "stage": "new",
            "stop_reason": "",
            "next_action": "start",
        }
    manifest, mf_err = _read_manifest_ro(wd)
    if mf_err:
        return {
            "exists": True,
            "compatible": False,
            "work_dir": str(wd),
            "game": game,
            "stage": "corrupt",
            "stop_reason": mf_err,
            "next_action": "inspect_or_recover",
        }

    sq = _read_sqlite_meta_ro(wd)
    recorded_sha = _normalize_sha((manifest or {}).get("source_xml_sha256"))
    if not recorded_sha and (wd / "orig_backup.xml").is_file():
        recorded_sha = _sha256_file(wd / "orig_backup.xml")

    def _safe_canon(val: str) -> str:
        s = str(val or "").strip()
        if not s:
            return ""
        try:
            return canonicalize_game_id(s)
        except ValueError:
            return s.lower()

    req_game = ""
    if str(game or "").strip():
        try:
            req_game = canonicalize_game_id(game)
        except ValueError as exc:
            return {
                "exists": True,
                "compatible": False,
                "work_dir": str(wd),
                "game": "",
                "stage": "invalid_game",
                "stop_reason": f"UNKNOWN_GAME_PROFILE: {exc}",
                "next_action": "provide_valid_game",
            }

    mf_game = _safe_canon(str((manifest or {}).get("game") or ""))
    sq_game = _safe_canon(str(sq.get("game") or ""))

    project_id = str(sq.get("project_id") or (manifest or {}).get("project_id") or "")
    logical_mod_key = str((manifest or {}).get("logical_mod_key") or sq.get("logical_mod_key") or "")
    scope = (manifest or {}).get("scope")

    actual_sha = ""
    compatible = True
    stop_reason = ""
    next_action = "progress"
    expected_game = mf_game or sq_game
    eff_game = expected_game or req_game

    if sq.get("error"):
        compatible = False
        stop_reason = f"CORRUPT_SQLITE: {sq['error']}"
        next_action = "inspect_or_recover"
    elif mf_game and sq_game and mf_game != sq_game:
        compatible = False
        stop_reason = f"GAME_PROFILE_CONFLICT: manifest={mf_game} sqlite={sq_game}"
        next_action = "inspect_or_recover"
    elif req_game and expected_game and req_game != expected_game:
        compatible = False
        stop_reason = f"GAME_PROFILE_MISMATCH: expected={expected_game} got={req_game}"
        next_action = "use_matching_game_profile"
    elif not eff_game:
        compatible = False
        stop_reason = "GAME_PROFILE_MISSING"
        next_action = "specify_game_profile"
    else:
        try:
            canonicalize_game_id(eff_game)
        except ValueError as exc:
            compatible = False
            stop_reason = f"UNKNOWN_GAME_PROFILE: {exc}"
            next_action = "provide_valid_game"

    if xml_path is not None:
        xp = Path(xml_path)
        if not xp.is_file():
            compatible = False
            stop_reason = f"xml_not_found: {xp}"
            next_action = "provide_valid_xml"
        else:
            actual_sha = _sha256_file(xp)
            if recorded_sha and actual_sha != recorded_sha:
                compatible = False
                stop_reason = "source_xml_mismatch"
                next_action = "update_preview_or_new_work"

    def _cat_from_chunk(chunk_name: str, chunks_meta: dict[str, Any]) -> str:
        meta = chunks_meta.get(chunk_name)
        if isinstance(meta, dict) and meta.get("type"):
            return str(meta["type"]).strip().lower()
        pref = chunk_name.split("_", 1)[0].strip().lower()
        return {
            "ent": "entity",
            "entity": "entity",
            "book": "book",
            "books": "book",
            "quest": "quest",
            "quests": "quest",
            "dial": "dialogue",
            "dialogue": "dialogue",
            "scpt": "script",
            "script": "script",
            "status": "status",
        }.get(pref, pref or "other")

    chunks_meta = (manifest or {}).get("chunks") if isinstance((manifest or {}).get("chunks"), dict) else {}
    cat_req: dict[str, int] = {}
    for cname, cmeta in chunks_meta.items():
        if isinstance(cmeta, dict):
            cat = _cat_from_chunk(str(cname), chunks_meta)
            cat_req[cat] = cat_req.get(cat, 0) + int(cmeta.get("count") or 0)
    cat_val: dict[str, int] = {}
    cat_rev: dict[str, int] = {}
    for cname, st_name, cnt in (sq.get("chunk_status_counts") or []):
        cat = _cat_from_chunk(cname, chunks_meta)
        if st_name == "validated":
            cat_val[cat] = cat_val.get(cat, 0) + cnt
        elif st_name == "review":
            cat_rev[cat] = cat_rev.get(cat, 0) + cnt
    categories: dict[str, dict[str, Any]] = {}
    for cat in sorted(set(cat_req) | set(cat_val) | set(cat_rev)):
        req_c = cat_req.get(cat, 0)
        val_c = cat_val.get(cat, 0)
        rev_c = cat_rev.get(cat, 0)
        rem_c = max(0, req_c - val_c) if req_c > 0 else 0
        if rev_c > 0:
            c_status = "blocked_review"
        elif req_c > 0 and rem_c == 0:
            c_status = "complete"
        elif val_c > 0 and rem_c > 0:
            c_status = "in_progress"
        elif rem_c > 0:
            c_status = "pending"
        else:
            c_status = "complete"
        categories[cat] = {
            "required": req_c,
            "validated": val_c,
            "remaining": rem_c,
            "review": rev_c,
            "status": c_status,
        }

    required_total = len(((manifest or {}).get("translation_plan") or {}).get("required_indices") or [])
    validated_records = sq.get("validated_records")
    review_records = int(sq.get("review_records") or 0)
    partial_tasks = int(sq.get("partial_tasks") or 0)
    expired_tasks = int(sq.get("expired_tasks") or 0)
    remaining_records = (
        max(0, required_total - int(validated_records))
        if (required_total > 0 and validated_records is not None)
        else None
    )

    all_done = (
        sq.get("open_tasks") == 0
        and partial_tasks == 0
        and review_records == 0
        and (remaining_records is None or remaining_records == 0)
    )
    if compatible and all_done:
        stage = "ready_to_finalize"
        next_action = "finalize"
    elif compatible and sq.get("exists"):
        stage = "in_progress"
        next_action = "next_task"
    elif compatible:
        stage = "prepared"
        next_action = "start"
    else:
        stage = "incompatible"

    return {
        "exists": True,
        "compatible": compatible,
        "work_dir": str(wd),
        "game": eff_game,
        "logical_mod_key": logical_mod_key,
        "project_id": project_id,
        "schema_version": sq.get("schema_version"),
        "source_xml_sha256": recorded_sha,
        "provided_xml_sha256": actual_sha,
        "scope": scope,
        "stage": stage,
        "open_tasks": sq.get("open_tasks"),
        "partial_tasks": partial_tasks,
        "expired_tasks": expired_tasks,
        "validated_records": validated_records,
        "required_total": required_total or None,
        "remaining_records": remaining_records,
        "review_records": review_records,
        "categories": categories,
        "stop_reason": stop_reason,
        "next_action": next_action,
    }


def discover_candidates(parent_dir: str | Path, *, logical_mod_key: str = "") -> list[dict[str, Any]]:
    """Find legacy/suffixed/versioned candidate work directories without mutating anything (WM-02.03)."""
    parent = Path(parent_dir)
    if not parent.is_dir():
        return []
    key_l = logical_mod_key.strip().lower()
    results: list[dict[str, Any]] = []
    for entry in sorted(parent.iterdir()):
        if not entry.is_dir():
            continue
        has_marker = (entry / "manifest.json").is_file() or (entry / "state" / "project.sqlite").is_file()
        if not has_marker:
            continue
        info = inspect_project(entry)
        if key_l:
            name_hit = key_l in entry.name.lower()
            meta_hit = key_l in str(info.get("logical_mod_key", "")).lower()
            if not (name_hit or meta_hit):
                continue
        results.append(info)
    return results


class ProjectService:
    """Single-active-project session manager with stale-response generation guards (WM-02.04)."""

    def __init__(self) -> None:
        self.session_id = uuid.uuid4().hex
        self._generation = 0
        self.active: ProjectSession | None = None

    def open_project(
        self,
        work_dir: str | Path,
        *,
        xml_path: str | Path | None = None,
        game: str = "",
        read_only: bool = True,
        only: Any = None,
        only_present: bool = False,
    ) -> ProjectSession:
        from translator.scope_filter import normalize_only_scope, validate_scope_prepared

        # Validate temporary scope BEFORE closing active session so failure opening B leaves A intact (BMT-13).
        norm_only = normalize_only_scope(only, present=only_present)
        info = inspect_project(work_dir, xml_path=xml_path, game=game)
        if not info.get("compatible", False):
            raise ValueError(f"Cannot open project ({info.get('stop_reason')}): {info.get('next_action')}")
        if norm_only is not None:
            manifest, _ = _read_manifest_ro(Path(work_dir))
            validate_scope_prepared(manifest, norm_only)
        resolved_game = str(info.get("game") or game)
        # Resolve GameProfile before closing current session so failure opening B leaves A intact (BMT-08).
        profile = build_game_profile(resolved_game)
        self.close_project()
        self._generation += 1
        session = ProjectSession(
            session_id=self.session_id,
            generation=self._generation,
            game=profile.game_id,
            work_dir=Path(work_dir),
            project_id=str(info.get("project_id") or ""),
            source_xml_sha256=str(info.get("source_xml_sha256") or ""),
            read_only=read_only,
            document_revision=0,
            active=True,
            profile=profile,
            metadata=info,
            only_scope=norm_only,
        )
        self.active = session
        return session

    def is_current(self, generation: int, project_id: str = "") -> bool:
        if self.active is None or not self.active.active:
            return False
        if self.active.generation != generation:
            return False
        if project_id and self.active.project_id != project_id:
            return False
        return True

    def close_project(self) -> None:
        if self.active is not None:
            self.active.active = False
            self.active = None
            self._generation += 1
