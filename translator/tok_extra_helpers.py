"""Pure helpers for TOK-25..TOK-30: stable prefixes, short submit keys, schema audit, negative cache, complexity, loop guard."""
from __future__ import annotations

import json
import re
from collections import OrderedDict
from typing import Any

from translator.tok_helpers import compute_ruleset_id

_FORMAT_RISK_RE = re.compile(r"\[\[[A-Z]+\d+\]\]|<[^>]+>|\[pagebreak\]|%[A-Za-z0-9_]+|\{[0-9]+\}")


# --- TOK-25: Deterministic cache-friendly prefix ---
def build_stable_prompt_prefix(game_id: str, kind: str, rules_text: str) -> dict[str, str]:
    """Build a deterministic prefix with no timestamps, paths, or random IDs."""
    gid = str(game_id or "").strip().lower()
    k = str(kind or "").strip().lower()
    rules = str(rules_text or "").strip()
    prefix = f"game={gid}\nkind={k}\nrules:\n{rules}"
    return {"ruleset_id": compute_ruleset_id(gid, k, rules), "prefix": prefix}


# --- TOK-26: Short submit key mapping (lossless, strict) ---
def map_short_submit_keys(targets: dict[str, Any]) -> dict[str, str]:
    """Return immutable short_id -> original_key map preserving target order."""
    return {str(i): str(k) for i, k in enumerate(targets.keys(), 1)}


def expand_short_submit_keys(short_map: dict[str, str], short_translations: dict[str, str]) -> dict[str, Any]:
    """Expand short submit keys back to original IDs, rejecting missing or unknown keys."""
    expected = set(short_map.keys())
    normalized = {str(k): v for k, v in short_translations.items()}
    got = set(normalized.keys())
    missing = sorted(expected - got)
    extra = sorted(got - expected)
    if missing or extra:
        return {"ok": False, "error": {"code": "key_mismatch", "missing": missing, "extra": extra}}
    return {
        "ok": True,
        "translations": {short_map[k]: normalized[k] for k in short_map},
    }


# --- TOK-27: MCP tool schema overhead audit ---
def measure_mcp_tools_overhead(tools: list[dict[str, Any]]) -> dict[str, Any]:
    rows = []
    for t in tools:
        sz = len(json.dumps(t, ensure_ascii=False).encode("utf-8"))
        rows.append({"name": str(t.get("name") or ""), "bytes": sz})
    rows.sort(key=lambda r: (-r["bytes"], r["name"]))
    total = sum(r["bytes"] for r in rows)
    return {"tool_count": len(rows), "total_bytes": total, "top_5": rows[:5]}


# --- TOK-28: Safe negative lookup cache (confirmed empty only) ---
class NegativeLookupCache:
    """Bounded LRU caching ONLY confirmed empty results (never missing/error/scan_capped)."""

    def __init__(self, max_entries: int = 512) -> None:
        self.max_entries = max(1, int(max_entries))
        self.version = 0
        self._store: OrderedDict[tuple[Any, ...], bool] = OrderedDict()

    def bump_version(self) -> None:
        self.version += 1
        self._store.clear()

    def _key(self, game: str, source: str, mode: str, query: str) -> tuple[Any, ...]:
        return (self.version, game.strip().lower(), source.strip().lower(), mode.strip().lower(), query.strip().lower())

    def has_confirmed_miss(self, game: str, source: str, mode: str, query: str) -> bool:
        k = self._key(game, source, mode, query)
        if k in self._store:
            self._store.move_to_end(k)
            return True
        return False

    def record(self, game: str, source: str, mode: str, query: str, result: dict[str, Any]) -> bool:
        """Cache ONLY when status=='ready', total==0, and not scan_capped."""
        if result.get("status") != "ready" or int(result.get("total") or 0) != 0 or result.get("scan_capped"):
            return False
        k = self._key(game, source, mode, query)
        self._store[k] = True
        self._store.move_to_end(k)
        while len(self._store) > self.max_entries:
            self._store.popitem(last=False)
        return True


# --- TOK-29: Pre-dispatch complexity estimation ---
def estimate_task_complexity(targets: dict[str, str], target_meta: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """Estimate semantic and format risk without calling an LLM."""
    meta = target_meta or {}
    total_chars = sum(len(str(v)) for v in targets.values())
    marker_hits = sum(len(_FORMAT_RISK_RE.findall(str(v))) for v in targets.values())
    has_script = any(str((meta.get(k) or {}).get("grup") or "").upper() == "SCPT" for k in targets)
    speakers = {str((meta.get(k) or {}).get("speaker") or "") for k in targets if (meta.get(k) or {}).get("speaker")}
    format_risk = "high" if (has_script or marker_hits >= 5) else ("medium" if marker_hits > 0 else "low")
    semantic_risk = "high" if (len(speakers) >= 3 or total_chars >= 4000) else ("medium" if total_chars >= 1200 else "low")
    tier = "small" if ("high" in (format_risk, semantic_risk)) else "normal"
    return {
        "target_count": len(targets),
        "total_chars": total_chars,
        "marker_hits": marker_hits,
        "speaker_count": len(speakers),
        "has_script": has_script,
        "format_risk": format_risk,
        "semantic_risk": semantic_risk,
        "recommended_batch": tier,
    }


# --- TOK-30: No-progress loop detector ---
def detect_noop_loop(recent_calls: list[dict[str, Any]], *, threshold: int = 3) -> dict[str, Any]:
    """Detect repeated identical calls/errors without state advancement."""
    if len(recent_calls) < threshold:
        return {"loop_detected": False, "repeat_count": 0}
    tail = recent_calls[-threshold:]
    sigs = [json.dumps(c, sort_keys=True, ensure_ascii=False) for c in tail]
    if len(set(sigs)) == 1:
        return {"loop_detected": True, "repeat_count": threshold, "signature_preview": sigs[0][:120]}
    return {"loop_detected": False, "repeat_count": 1}
