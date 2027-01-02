"""Targeted policy audit and repair queuing for already-accepted translations.

Scans finalized ``out/*.json`` outputs (including ``_bdd_auto.json`` and DONE
chunks) without reopening entire chunks, and optionally enqueues only flagged
indices into ``reports/review.jsonl`` for safe review/import.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

from translator import agent_queue


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _classify_origin(output_rel: str) -> str:
    name = Path(output_rel).name.lower()
    if name == "_bdd_auto.json":
        return "bdd_auto"
    if name == "_tm_auto.json":
        return "tm_auto"
    if name == "_update_auto.json":
        return "update_auto"
    if name == "manual.json":
        return "manual"
    return "chunk"


def _iter_output_files(work_dir: Path, registry: dict[str, Any]) -> list[str]:
    rels: list[str] = []
    seen: set[str] = set()
    for rel in sorted((registry.get("outputs") or {}).keys()):
        norm = str(rel).replace("\\", "/")
        if norm not in seen and (work_dir / norm).is_file():
            seen.add(norm)
            rels.append(norm)
    out_dir = work_dir / "out"
    if out_dir.is_dir():
        for fp in sorted(out_dir.glob("*.json")):
            norm = f"out/{fp.name}"
            if norm not in seen:
                seen.add(norm)
                rels.append(norm)
    return rels


def _load_existing_pending_keys(review_path: Path) -> set[tuple[int, str]]:
    if not review_path.is_file():
        return set()
    keys: set[tuple[int, str]] = set()
    for line in review_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        status = str(row.get("status") or "").lower()
        decision = str(row.get("decision") or "").lower()
        if status in ("review", "blocked", "error") and decision not in ("resolved", "accepted", "fixed"):
            try:
                keys.add((int(row["idx"]), str(row.get("reason") or "")))
            except (KeyError, TypeError, ValueError):
                continue
    return keys


def backup_output_file(work_dir: Path, output_rel: str, *, stamp: str | None = None) -> Path | None:
    """Copy an existing out/*.json into state/backups/pre_policy_repair before patching."""
    src = work_dir / output_rel
    if not src.is_file():
        return None
    tag = stamp or time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    dst_dir = work_dir / "state" / "backups" / "pre_policy_repair"
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / f"{Path(output_rel).name}.{tag}.bak"
    if not dst.exists():
        shutil.copy2(src, dst)
    return dst


def scan_accepted_policy_violations(
    tool: Any,
    work_dir: Path | str,
    *,
    rule: str | None = None,
    enqueue: bool = False,
    limit: int = 50,
    only: Any = None,
) -> dict[str, Any]:
    """Scan accepted ``out/*.json`` entries for validation errors without mutating DONE chunks.

    When ``only`` is set, scan only indices assigned to those prepared work kinds.
    When ``enqueue=True``, append only newly flagged entries to ``reports/review.jsonl``
    with ``status="blocked"`` so review export/import can repair them row by row.
    """
    wd = Path(work_dir).resolve()
    manifest, registry, esps = agent_queue._load_project_context(tool, wd)
    source_sha = str(manifest.get("source_xml_sha256") or "")
    rule_filter = str(rule or "").strip() or None
    cap = max(1, min(500, int(limit or 50)))
    from translator.scope_filter import normalize_only_scope, validate_scope_prepared
    only_scope = normalize_only_scope(only, present=only is not None)
    validate_scope_prepared(manifest, only_scope)
    scoped_indices = None
    if only_scope is not None:
        scoped_indices = {
            idx
            for unit in agent_queue._ordered_work_units(manifest, registry)
            if unit["kind"] in only_scope
            for idx in unit["expected_indices"]
        }

    violations: list[dict[str, Any]] = []
    by_origin: Counter[str] = Counter()
    by_file: Counter[str] = Counter()
    by_rule: Counter[str] = Counter()

    for output_rel in _iter_output_files(wd, registry):
        fp = wd / output_rel
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(raw, dict):
            continue
        origin = _classify_origin(output_rel)
        for key, value in raw.items():
            key_s = str(key)
            if not key_s.isdecimal() or not isinstance(value, str) or not value.strip():
                continue
            idx = int(key_s)
            if idx < 0 or idx >= len(esps):
                continue
            if scoped_indices is not None and idx not in scoped_indices:
                continue
            esp = esps[idx]
            errors, _warnings = tool._validate_record_translation(esp, value)
            if not errors:
                continue
            if rule_filter:
                matched = [err for err in errors if err == rule_filter]
                if not matched:
                    continue
                errors = matched
            orig = esp.findtext("ORIGINAL") or ""
            reason = f"policy_repair: {', '.join(errors)}"
            item = {
                "schema_version": 1,
                "source_xml_sha256": source_sha,
                "idx": idx,
                "grup": esp.findtext("GRUP") or "",
                "champ": esp.findtext("CHAMP") or "",
                "edid": esp.findtext("EDID") or "",
                "output_rel": output_rel,
                "origin": origin,
                "errors": list(errors),
                "reason": reason,
                "status": "blocked",
                "decision": "",
                "orig_sha256": _sha256_text(orig),
                "original": orig,
                "translation": value,
            }
            violations.append(item)
            by_origin[origin] += 1
            by_file[output_rel] += 1
            for err in errors:
                by_rule[err] += 1

    enqueued_count = 0
    already_queued_count = 0
    review_path = wd / "reports" / "review.jsonl"
    if enqueue and violations:
        existing_lines = (
            [ln for ln in review_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            if review_path.is_file()
            else []
        )
        pending_keys = _load_existing_pending_keys(review_path)
        new_lines: list[str] = []
        for item in violations:
            k = (int(item["idx"]), str(item["reason"]))
            if k in pending_keys:
                already_queued_count += 1
                continue
            pending_keys.add(k)
            new_lines.append(json.dumps(item, ensure_ascii=False))
        if new_lines:
            merged = "\n".join(existing_lines + new_lines) + "\n"
            _write_text_atomic(review_path, merged)
            enqueued_count = len(new_lines)

    return {
        "ok": True,
        "work_dir": str(wd),
        "rule_filter": rule_filter,
        "effective_only": list(only_scope) if only_scope is not None else None,
        "total_violations": len(violations),
        "by_origin": dict(sorted(by_origin.items())),
        "by_rule": dict(sorted(by_rule.items())),
        "by_file": dict(sorted(by_file.items())),
        "enqueued": enqueued_count,
        "already_queued": already_queued_count,
        "review_log": str(review_path),
        "items": violations[:cap],
        "truncated": len(violations) > cap,
    }
