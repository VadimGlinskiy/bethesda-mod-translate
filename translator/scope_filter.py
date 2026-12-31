"""Canonical temporary category scope filtering for existing projects (BMT-13).

Separates permanent preparation scope (manifest.only_kinds) from temporary
session/call filtering. Never mutates manifest.json, project_id, or chunks.
"""
from __future__ import annotations

from typing import Any

VALID_SCOPE_KINDS: tuple[str, ...] = ("entity", "script", "quest", "book", "dialogue")
_VALID_SET: frozenset[str] = frozenset(VALID_SCOPE_KINDS)

SCOPE_KIND_ALIASES: dict[str, str] = {
    "entity": "entity",
    "entities": "entity",
    "ent": "entity",
    "script": "script",
    "scripts": "script",
    "quest": "quest",
    "quests": "quest",
    "book": "book",
    "books": "book",
    "dialogue": "dialogue",
    "dialogues": "dialogue",
    "dial": "dialogue",
}


class ScopeError(ValueError):
    """Structured scope error carrying a stable machine code."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details or {})

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, **self.details}


def normalize_only_scope(raw: Any, *, present: bool = False) -> tuple[str, ...] | None:
    """Normalize `only` from list/tuple/CSV string into sorted unique canonical kinds.

    Raises ScopeError('invalid_scope', ...) on null (when explicitly passed), empty list,
    empty items, non-string values, or unknown categories.
    """
    if raw is None:
        if present:
            raise ScopeError("invalid_scope", "'only' cannot be null; omit it to clear the filter")
        return None
    items: list[Any]
    if isinstance(raw, str):
        if not raw.strip():
            raise ScopeError("invalid_scope", "'only' cannot be empty")
        items = raw.split(",")
    elif isinstance(raw, (list, tuple)):
        if len(raw) == 0:
            raise ScopeError("invalid_scope", "'only' must be a non-empty list of categories")
        items = list(raw)
    else:
        raise ScopeError("invalid_scope", f"invalid 'only' type: {type(raw).__name__}; expected list or string")

    out: set[str] = set()
    bad: list[str] = []
    for elem in items:
        if not isinstance(elem, str):
            raise ScopeError("invalid_scope", f"invalid category entry type: {type(elem).__name__}")
        tok = elem.strip().lower()
        if not tok:
            raise ScopeError("invalid_scope", "'only' contains an empty category entry")
        mapped = SCOPE_KIND_ALIASES.get(tok)
        if mapped is None:
            bad.append(tok)
        else:
            out.add(mapped)
    if bad:
        raise ScopeError(
            "invalid_scope",
            f"unknown category(ies): {', '.join(bad)}. Allowed: {', '.join(VALID_SCOPE_KINDS)}",
            {"unknown": bad, "allowed": list(VALID_SCOPE_KINDS)},
        )
    if not out:
        raise ScopeError("invalid_scope", "'only' resolved to no categories")
    return tuple(sorted(out))


def prepared_kinds_from_manifest(manifest: dict[str, Any] | None) -> tuple[str, ...]:
    """Return canonical translatable kinds prepared in manifest.json."""
    if not isinstance(manifest, dict):
        return VALID_SCOPE_KINDS
    raw_only = manifest.get("only_kinds")
    if isinstance(raw_only, (list, tuple)) and raw_only:
        mapped = {SCOPE_KIND_ALIASES[str(k).strip().lower()] for k in raw_only if str(k).strip().lower() in SCOPE_KIND_ALIASES}
        if mapped:
            return tuple(sorted(mapped))
    # Full prepare without explicit only_kinds prepares all applicable categories
    return tuple(sorted(VALID_SCOPE_KINDS))


def validate_scope_prepared(manifest: dict[str, Any] | None, requested: tuple[str, ...] | None) -> None:
    """Reject any requested category that was not prepared in manifest.only_kinds."""
    if requested is None:
        return
    available = prepared_kinds_from_manifest(manifest)
    avail_set = set(available)
    missing = [k for k in requested if k not in avail_set]
    if missing:
        raise ScopeError(
            "scope_not_prepared",
            f"Requested categor(ies) not prepared in this project: {', '.join(missing)}. Available: {', '.join(available)}",
            {
                "requested": list(requested),
                "available": list(available),
                "missing": missing,
                "next_action": "use_prepare_extend_scope_or_choose_available",
            },
        )


def narrow_scope(
    session_scope: tuple[str, ...] | None,
    call_scope: tuple[str, ...] | None,
) -> tuple[str, ...] | None:
    """Ensure a per-call scope only narrows (never widens) the active session scope."""
    if call_scope is None:
        return session_scope
    if session_scope is None:
        return call_scope
    sess_set = set(session_scope)
    outside = [k for k in call_scope if k not in sess_set]
    if outside:
        raise ScopeError(
            "scope_mismatch",
            f"Call scope {list(call_scope)} exceeds active session scope {list(session_scope)}",
            {
                "session_scope": list(session_scope),
                "requested_scope": list(call_scope),
                "outside": outside,
            },
        )
    return call_scope


def build_scope_summary(
    categories: dict[str, dict[str, Any]] | None,
    *,
    requested: tuple[str, ...] | None,
    effective: tuple[str, ...] | None,
) -> dict[str, Any]:
    """Compute a read-only scope summary without mutating global project stage."""
    cats = categories or {}
    eff = effective if effective is not None else tuple(sorted(k for k in cats.keys() if k in _VALID_SET))
    eff_set = set(eff)

    in_scope_cats = {k: cats[k] for k in eff if k in cats}
    out_scope_cats = {k: v for k, v in cats.items() if k in _VALID_SET and k not in eff_set}

    in_required = sum(int(v.get("required") or 0) for v in in_scope_cats.values())
    in_remaining = sum(int(v.get("remaining") or 0) for v in in_scope_cats.values())
    in_review = sum(int(v.get("review") or 0) for v in in_scope_cats.values())
    out_remaining = sum(int(v.get("remaining") or 0) for v in out_scope_cats.values())
    out_review = sum(int(v.get("review") or 0) for v in out_scope_cats.values())

    if in_review > 0:
        stage = "blocked_review"
        reason = "scope_review_pending"
        next_action = "review"
    elif in_remaining > 0:
        stage = "in_progress"
        reason = "scope_work_remaining"
        next_action = "next_task"
    elif in_required == 0:
        stage = "empty_prepared"
        reason = "no_targets_in_requested_scope"
        next_action = "clear_scope_or_continue"
    elif out_remaining > 0 or out_review > 0:
        stage = "complete_partial"
        reason = "requested_scope_complete"
        next_action = "reopen_without_only_to_continue"
    else:
        stage = "complete"
        reason = "all_categories_complete"
        next_action = "finalize"

    return {
        "requested": list(requested) if requested is not None else None,
        "effective": list(eff) if eff is not None else None,
        "stage": stage,
        "reason": reason,
        "next_action": next_action,
        "in_scope": {
            "required": in_required,
            "remaining": in_remaining,
            "review": in_review,
        },
        "outside_scope": {
            "remaining": out_remaining,
            "review": out_review,
        },
        "categories": in_scope_cats,
    }
