"""Pure helpers for TOK-21..TOK-24: model budget profiles, adaptive batch sizing, and regression guards."""
from __future__ import annotations

from typing import Any

# --- TOK-21: Model budget profiles ---
MODEL_BUDGET_PROFILES: dict[str, dict[str, Any]] = {
    "auto": {"max_targets": 25, "response_budget_bytes": 48 * 1024, "include_examples": False, "reserve_ratio": 0.35},
    "compact": {"max_targets": 20, "response_budget_bytes": 24 * 1024, "include_examples": False, "reserve_ratio": 0.40},
    "balanced": {"max_targets": 30, "response_budget_bytes": 48 * 1024, "include_examples": True, "reserve_ratio": 0.35},
    "quality": {"max_targets": 20, "response_budget_bytes": 96 * 1024, "include_examples": True, "reserve_ratio": 0.35},
    "local-small": {"max_targets": 8, "response_budget_bytes": 12 * 1024, "include_examples": False, "reserve_ratio": 0.50},
    "debug": {"max_targets": 10, "response_budget_bytes": 64 * 1024, "include_examples": True, "reserve_ratio": 0.30},
}


def resolve_budget_profile(name: str | None) -> tuple[str, dict[str, Any]]:
    """Return canonical profile name and limits; unknown names fall back to conservative 'balanced'."""
    key = str(name or "auto").strip().lower()
    if key in MODEL_BUDGET_PROFILES:
        return key, dict(MODEL_BUDGET_PROFILES[key])
    return "balanced", dict(MODEL_BUDGET_PROFILES["balanced"])


# --- TOK-22: Adaptive batch sizing for subsequent tasks only ---
def adapt_batch_size(
    current_size: int,
    *,
    overflow: bool = False,
    error_count: int = 0,
    clean_streak: int = 0,
    min_size: int = 5,
    max_size: int = 60,
) -> int:
    """Shrink on overflow/errors, grow gradually after sustained clean streak."""
    cur = max(min_size, min(max_size, int(current_size)))
    if overflow:
        return max(min_size, cur // 2)
    if error_count >= 2:
        return max(min_size, cur - max(2, cur // 4))
    if error_count == 1:
        return max(min_size, cur - 2)
    if clean_streak >= 3:
        return min(max_size, cur + max(1, cur // 5))
    return cur


# --- TOK-24: Token & quality regression guard ---
def check_tok_regressions(
    baseline: dict[str, Any],
    current: dict[str, Any],
    *,
    max_bytes_growth_pct: float = 10.0,
) -> dict[str, Any]:
    """Flag size growth above threshold or any target loss / quality regression."""
    issues: list[dict[str, Any]] = []

    if int(current.get("dropped_targets") or 0) > 0:
        issues.append({"code": "dropped_targets", "count": int(current["dropped_targets"])})
    if int(current.get("marker_errors") or 0) > 0:
        issues.append({"code": "marker_errors", "count": int(current["marker_errors"])})
    if int(current.get("forbidden_glyph_errors") or 0) > 0:
        issues.append({"code": "forbidden_glyph_errors", "count": int(current["forbidden_glyph_errors"])})

    for key in ("tools_list_bytes", "total_response_bytes"):
        b_val = float(baseline.get(key) or 0)
        c_val = float(current.get(key) or 0)
        if b_val > 0:
            growth = ((c_val - b_val) / b_val) * 100.0
            if growth > max_bytes_growth_pct:
                issues.append({
                    "code": f"{key}_regression",
                    "baseline": b_val,
                    "current": c_val,
                    "growth_pct": round(growth, 2),
                })

    return {"ok": not issues, "issues": issues}
