"""Compact, lossless token-efficiency helpers for TOK-04..TOK-09.

Pure functions with zero external dependencies; never mutate project state or drop target rows.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

_MARKER_RE = re.compile(r"\[\[[A-Z]+\d+\]\]|<[^>]+>|\[pagebreak\]|%[A-Za-z0-9_]+")
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n{2,}")


def extract_relevant_snippet(text: str, query: str, *, max_chars: int = 240, source: str = "bdd") -> dict[str, Any]:
    """Extract a whole sentence/paragraph containing query without splitting markers (TOK-04)."""
    full = str(text or "")
    evidence_id = hashlib.sha256(f"{source}:{full}".encode("utf-8")).hexdigest()[:12]
    if len(full) <= max_chars:
        return {
            "snippet": full,
            "truncated": False,
            "evidence_id": evidence_id,
            "source": source,
            "char_len": len(full),
        }

    ql = (query or "").strip().lower()
    segments = [seg.strip() for seg in _SENT_SPLIT_RE.split(full) if seg.strip()]
    chosen = ""
    if ql:
        for seg in segments:
            if ql in seg.lower():
                chosen = seg
                break
    if not chosen:
        chosen = segments[0] if segments else full

    if len(chosen) > max_chars:
        # Cut cleanly outside any engine marker
        pos = ql and chosen.lower().find(ql)
        start = max(0, (pos - max_chars // 3)) if (ql and isinstance(pos, int) and pos >= 0) else 0
        end = min(len(chosen), start + max_chars)
        for m in _MARKER_RE.finditer(chosen):
            if m.start() < start < m.end():
                start = m.start()
            if m.start() < end < m.end():
                end = m.end()
        chosen = chosen[start:end].strip()

    return {
        "snippet": chosen,
        "truncated": chosen != full,
        "evidence_id": evidence_id,
        "source": source,
        "char_len": len(full),
    }


def check_response_budget(payload: dict[str, Any], *, max_bytes: int = 64 * 1024) -> dict[str, Any]:
    """Evaluate UTF-8 byte budget without dropping targets or corrupting JSON (TOK-05)."""
    raw_bytes = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    if raw_bytes <= max_bytes:
        return {"within_budget": True, "bytes": raw_bytes, "max_bytes": max_bytes, "payload": payload}
    out = dict(payload)
    omitted: list[str] = []
    # Strip optional reference-only fields first; never drop targets/errors/ids.
    for opt_key in ("examples", "context_examples", "history", "evidence"):
        if opt_key in out:
            out.pop(opt_key, None)
            omitted.append(opt_key)
            if len(json.dumps(out, ensure_ascii=False).encode("utf-8")) <= max_bytes:
                break
    new_bytes = len(json.dumps(out, ensure_ascii=False).encode("utf-8"))
    out["budget_omitted"] = omitted
    return {
        "within_budget": new_bytes <= max_bytes,
        "bytes": new_bytes,
        "max_bytes": max_bytes,
        "omitted": omitted,
        "payload": out,
    }


def compute_ruleset_id(game_id: str, kind: str, rules_text: str) -> str:
    """Stable deterministic ruleset identifier for TOK-07."""
    blob = f"{(game_id or '').strip().lower()}|{(kind or '').strip().lower()}|{rules_text or ''}"
    return "rs_" + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def compact_task_terms(payload: dict[str, Any]) -> dict[str, Any]:
    """Losslessly deduplicate repeated translations in target_terms via a shared terms table (TOK-08)."""
    out = dict(payload)
    target_terms = out.get("target_terms")
    if not isinstance(target_terms, dict) or not target_terms:
        return out
    shared: dict[str, str] = dict(out.get("terms") or {})
    refs: dict[str, list[str]] = {}
    overrides: dict[str, dict[str, str]] = {}
    for tid, mapping in target_terms.items():
        if not isinstance(mapping, dict):
            continue
        t_refs: list[str] = []
        t_ovr: dict[str, str] = {}
        for src, dst in mapping.items():
            if src in shared and shared[src] == dst:
                t_refs.append(src)
            elif src not in shared:
                shared[src] = dst
                t_refs.append(src)
            else:
                # Conflicting override (homonym / context exception) stays explicit!
                t_ovr[src] = dst
        if t_refs or not t_ovr:
            refs[str(tid)] = t_refs
        if t_ovr:
            overrides[str(tid)] = t_ovr
    out["terms"] = shared
    out["target_term_refs"] = refs
    if overrides:
        out["target_term_overrides"] = overrides
    out.pop("target_terms", None)
    out["compact_terms_v"] = 1
    return out


def expand_task_terms(payload: dict[str, Any]) -> dict[str, Any]:
    """Reverse compact_task_terms back to full target_terms without data loss (TOK-08)."""
    if payload.get("compact_terms_v") != 1:
        return dict(payload)
    out = dict(payload)
    shared: dict[str, str] = dict(out.get("terms") or {})
    refs: dict[str, list[str]] = out.pop("target_term_refs", None) or {}
    overrides: dict[str, dict[str, str]] = out.pop("target_term_overrides", None) or {}
    out.pop("compact_terms_v", None)
    rebuilt: dict[str, dict[str, str]] = {}
    all_tids = sorted(set(refs.keys()) | set(overrides.keys()), key=lambda s: (len(s), s))
    for tid in all_tids:
        entry: dict[str, str] = {}
        for src in refs.get(tid, []):
            if src in shared:
                entry[src] = shared[src]
        for src, dst in overrides.get(tid, {}).items():
            entry[src] = dst
        rebuilt[tid] = entry
    out["target_terms"] = rebuilt
    return out


def read_neighbor_context(
    work_dir: Path,
    task_id: str,
    target_id: str,
    *,
    window: int = 2,
) -> dict[str, Any]:
    """Read-only neighbor lookup strictly scoped to an existing task file in work_dir (TOK-09)."""
    safe_task = str(task_id or "").strip()
    if not safe_task or any(ch in safe_task for ch in ("/", "\\", "..", "\x00")):
        return {"ok": False, "error": {"code": "bad_request", "message": "invalid task_id"}}
    task_file = Path(work_dir) / "state" / "tasks" / f"{safe_task}.json"
    if not task_file.is_file():
        return {"ok": False, "error": {"code": "not_found", "message": f"task not found: {safe_task}"}}
    try:
        data = json.loads(task_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": {"code": "internal_error", "message": str(exc)}}
    targets: dict[str, Any] = data.get("targets") or {}
    tid = str(target_id)
    if tid not in targets:
        return {"ok": False, "error": {"code": "target_not_found", "message": f"target '{tid}' not in task '{safe_task}'"}}
    ordered = list(targets.keys())
    idx = ordered.index(tid)
    w = max(0, min(10, int(window)))
    lo = max(0, idx - w)
    hi = min(len(ordered), idx + w + 1)
    meta = data.get("target_meta") or {}
    neighbors = [
        {"id": k, "text": targets[k], "meta": meta.get(k) or {}, "is_target": k == tid}
        for k in ordered[lo:hi]
    ]
    return {
        "ok": True,
        "task_id": safe_task,
        "target_id": tid,
        "window": w,
        "total_targets": len(ordered),
        "neighbors": neighbors,
    }
