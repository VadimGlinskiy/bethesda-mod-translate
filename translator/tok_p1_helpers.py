"""Compact, pure, zero-dependency helpers for TOK-12..TOK-20."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any

_TIER_ORDER: dict[str, int] = {
    "manual_decision": 0,
    "context_exact": 1,
    "exact": 2,
    "normalized": 3,
    "phrase": 4,
    "substring": 5,
}
_MARKER_RE = re.compile(r"\[\[[A-Z]+\d+\]\]|<[^>]+>|\[pagebreak\]|%[A-Za-z0-9_]+|\b\d+(?:\.\d+)?\b")
_ENTITY_GROUPS = frozenset({
    "ARMO", "WEAP", "CLOT", "AMMO", "ALCH", "INGR", "MISC", "KEYM",
    "SLGM", "APPA", "ACTI", "CONT", "DOOR", "FLOR", "FURN", "NPC_",
    "CREA", "FACT", "CELL", "WRLD", "CLAS", "RACE", "SPEL", "MGEF",
    "HDPT", "OMOD",
})


# --- TOK-12: Deterministic applicability ranking ---
def rank_search_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order candidates: manual_decision > context_exact > exact > normalized > phrase > substring."""
    return sorted(
        candidates,
        key=lambda c: (
            _TIER_ORDER.get(str(c.get("match_tier") or "substring"), 9),
            len(str(c.get("orig") or "")),
            str(c.get("grup") or ""),
            str(c.get("champ") or ""),
            str(c.get("trad") or ""),
        ),
    )


# --- TOK-13: Compact resume snapshot ---
def build_resume_snapshot(progress_data: dict[str, Any], *, game: str, ruleset_id: str = "") -> dict[str, Any]:
    """Extract a minimal resume snapshot without issuing a new task."""
    return {
        "game": game,
        "stage": progress_data.get("stage") or progress_data.get("status") or "unknown",
        "remaining": progress_data.get("remaining", 0),
        "open_tasks": progress_data.get("open_tasks", 0),
        "blocking_review": progress_data.get("blocking_review", progress_data.get("review_count", 0)),
        "active_task": progress_data.get("active_task"),
        "categories": progress_data.get("categories") or {},
        "ruleset_id": ruleset_id,
        "next_action": progress_data.get("next_action") or {},
    }


# --- TOK-14: Safe unambiguous entity reuse ---
def _sig_tokens(text: str) -> list[str]:
    return _MARKER_RE.findall(str(text or ""))


def find_unambiguous_entity_reuses(
    records: list[dict[str, Any]],
    approved_entities: dict[tuple[str, str, str], str],
) -> dict[str, Any]:
    """Propose exact reuse ONLY for unambiguous entity records (never dialogue/book/quest/script)."""
    reusable: list[dict[str, Any]] = []
    skipped_ambiguous = 0
    for rec in records:
        grup = str(rec.get("grup") or "").upper()
        champ = str(rec.get("champ") or "").upper()
        orig = str(rec.get("orig") or "")
        if grup not in _ENTITY_GROUPS or not orig.strip():
            continue
        key = (grup, champ, orig.strip().lower())
        if key not in approved_entities:
            continue
        trad = approved_entities[key]
        if _sig_tokens(orig) != _sig_tokens(trad):
            skipped_ambiguous += 1
            continue
        reusable.append({"id": rec.get("id"), "grup": grup, "champ": champ, "orig": orig, "trad": trad})
    return {"reusable": reusable, "count": len(reusable), "skipped_mismatch": skipped_ambiguous}


# --- TOK-15: Declarative HDPT/OMOD modifier preservation check ---
def validate_template_match(orig: str, base_pattern: str, candidate_ru: str) -> dict[str, Any]:
    """Guard against dropping prefix/suffix modifiers (e.g. 'Advanced .303 Receiver')."""
    orig_s = str(orig or "").strip()
    pat_s = str(base_pattern or "").strip()
    if orig_s.lower() == pat_s.lower():
        return {"ok": True, "exact": True, "extra_tokens": []}
    if pat_s.lower() in orig_s.lower():
        extra = re.sub(re.escape(pat_s), "", orig_s, flags=re.IGNORECASE).strip()
        if extra:
            return {
                "ok": False,
                "exact": False,
                "reason": "unhandled_modifier",
                "extra_tokens": extra.split(),
            }
    return {"ok": _sig_tokens(orig_s) == _sig_tokens(candidate_ru), "exact": False, "extra_tokens": []}


# --- TOK-16: Compact MCP submit ack ---
def compact_submit_ack(resp: dict[str, Any]) -> dict[str, Any]:
    """Strip redundant session/empty wrapper fields while keeping all recovery identifiers."""
    keep = (
        "task_id", "status", "accepted", "rejected", "rejected_details",
        "missing_keys", "normalized", "output_published", "op_id", "replayed",
        "next_action", "next_task",
    )
    out: dict[str, Any] = {}
    for k in keep:
        if k in resp and resp[k] is not None:
            out[k] = resp[k]
    # If next_task is already embedded, omit duplicate empty next_action
    if out.get("next_task") and not out.get("next_action"):
        out.pop("next_action", None)
    return out


# --- TOK-17: Batched snippet deduplication with back-references ---
def deduplicate_evidence_batch(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Deduplicate repeated evidence snippets across a batch using evidence_id references."""
    evidence_pool: dict[str, str] = {}
    compacted: list[dict[str, Any]] = []
    for item in items:
        eid = str(item.get("evidence_id") or "")
        snip = str(item.get("snippet") or "")
        row = {k: v for k, v in item.items() if k != "snippet"}
        if eid and snip:
            evidence_pool.setdefault(eid, snip)
            row["evidence_ref"] = eid
        else:
            row["snippet"] = snip
        compacted.append(row)
    return {"items": compacted, "evidence": evidence_pool}


# --- TOK-18: Compact glossary review grouping ---
def group_review_summary(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Separate blocking conflicts from optional variants and count unique translations."""
    blocking: list[dict[str, Any]] = []
    groups: dict[str, Counter[str]] = defaultdict(Counter)
    for it in items:
        if it.get("blocking", False):
            blocking.append(it)
            continue
        term = str(it.get("orig") or it.get("term") or "")
        trad = str(it.get("trad") or it.get("translation") or "")
        if term:
            groups[term][trad] += 1
    summary = [
        {"term": term, "variants": [{"trad": t, "count": c} for t, c in cnt.most_common()]}
        for term, cnt in sorted(groups.items())
    ]
    return {"blocking_count": len(blocking), "blocking": blocking, "groups": summary}


# --- TOK-19: Problem-only retry payload ---
def build_retry_payload(task_targets: dict[str, str], rejections: list[dict[str, Any]]) -> dict[str, Any]:
    """Emit ONLY rejected target IDs with their exact error codes/reasons."""
    items: list[dict[str, Any]] = []
    for rej in rejections:
        tid = str(rej.get("id") or "")
        if tid not in task_targets:
            continue
        items.append({
            "id": tid,
            "orig": task_targets[tid],
            "bad_translation": rej.get("translation", ""),
            "error_code": rej.get("code", "validation_error"),
            "reason": rej.get("reason", ""),
        })
    return {
        "retry_count": len(items),
        "accepted_untouched": max(0, len(task_targets) - len(items)),
        "items": items,
    }


# --- TOK-20: Token/traffic stats aggregation (no game text stored) ---
def summarize_token_stats(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate call counts, accepted rows, retries, and bytes without double-counting replays."""
    total_calls = 0
    replayed_calls = 0
    accepted_rows = 0
    req_bytes = 0
    resp_bytes = 0
    by_category: dict[str, dict[str, int]] = defaultdict(lambda: {"calls": 0, "accepted": 0, "resp_bytes": 0})
    for ev in events:
        total_calls += 1
        req_bytes += int(ev.get("request_bytes") or 0)
        resp_bytes += int(ev.get("response_bytes") or 0)
        cat = str(ev.get("category") or "service")
        by_category[cat]["calls"] += 1
        by_category[cat]["resp_bytes"] += int(ev.get("response_bytes") or 0)
        if ev.get("replayed"):
            replayed_calls += 1
        else:
            acc = int(ev.get("accepted") or 0)
            accepted_rows += acc
            by_category[cat]["accepted"] += acc
    return {
        "total_calls": total_calls,
        "replayed_calls": replayed_calls,
        "accepted_rows": accepted_rows,
        "total_request_bytes": req_bytes,
        "total_response_bytes": resp_bytes,
        "by_category": dict(by_category),
    }
