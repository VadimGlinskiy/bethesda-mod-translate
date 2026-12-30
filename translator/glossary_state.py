from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


GLOSSARY_STATE_SCHEMA_VERSION = 1
DECISION_ACTIONS = {"approve", "reject", "defer"}


class GlossaryStateError(ValueError):
    """The persistent glossary decision store is missing or invalid."""


def normalize_glossary_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", str(text or ""))
    normalized = normalized.replace("ё", "е").replace("Ё", "Е").casefold()
    return " ".join(normalized.split())


def glossary_context_key(
    *,
    grup: str,
    champ: str,
    sex: str = "",
    scope: str = "",
) -> str:
    fields = (
        str(grup or "").strip().upper(),
        str(champ or "").strip().upper(),
        str(sex or "").strip().upper(),
        normalize_glossary_text(scope),
    )
    return "|".join(fields)


def glossary_issue_id(
    term: str,
    *,
    grup: str,
    champ: str,
    sex: str = "",
    scope: str = "",
) -> str:
    identity = "\0".join((
        normalize_glossary_text(term),
        glossary_context_key(grup=grup, champ=champ, sex=sex, scope=scope),
    ))
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
    return f"gissue_{digest}"


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _state_paths(work_dir: Path) -> tuple[Path, Path]:
    state_dir = work_dir / "state"
    return state_dir / "glossary_decisions.json", state_dir / "glossary_initialized.json"


def _empty_state() -> dict[str, Any]:
    return {
        "schema_version": GLOSSARY_STATE_SCHEMA_VERSION,
        "revision": 0,
        "created_at": _now_utc(),
        "updated_at": _now_utc(),
        "decisions": {},
        "component_decisions": {},
        "orphaned_decisions": {},
        "legacy_unverified": {},
        "legacy_annotations": {},
        "markdown_notes": [],
    }


def _manual_markdown_sections(markdown: str | None) -> list[str]:
    if not markdown:
        return []
    lines = markdown.splitlines()
    keep = [True] * len(lines)
    for index, line in enumerate(lines):
        if line.startswith("# Mod Master Glossary"):
            keep[index] = False
        if line.startswith("## Conflicts and homonyms"):
            end = next((pos for pos in range(index + 1, len(lines)) if lines[pos].startswith("## ")), len(lines))
            for pos in range(index, end):
                keep[pos] = False
        if line.startswith("- ["):
            end = index
            while end + 1 < len(lines) and lines[end + 1].strip() and not lines[end + 1].startswith(("- [", "## ")):
                end += 1
            for pos in range(index, end + 1):
                keep[pos] = False
    retained = [line for index, line in enumerate(lines) if keep[index]]
    blocks: list[str] = []
    current: list[str] = []
    for line in retained:
        if not line.strip():
            if current:
                blocks.append("\n".join(current).strip())
                current = []
        else:
            current.append(line)
    if current:
        blocks.append("\n".join(current).strip())
    return [block for block in blocks if block]


def _legacy_decision(key: str, item: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    orig = str(item.get("orig") or key)
    grup = str(item.get("grup") or "")
    champ = str(item.get("champ") or "*")
    sex = str(item.get("sex") or "")
    issue_id = glossary_issue_id(orig, grup=grup, champ=champ, sex=sex)
    translation = str(item.get("ru") or "")
    event = {
        "action": "approve",
        "translation": translation,
        "author": "legacy-explicit-manual",
        "reason": "Migrated from an entry explicitly marked with source manual.",
        "at": _now_utc(),
    }
    decision = {
        "issue_id": issue_id,
        "term": orig,
        "term_key": normalize_glossary_text(orig),
        "context": {"grup": grup, "champ": champ, "sex": sex, "scope": ""},
        "action": "approve",
        "translation": translation,
        "author": event["author"],
        "reason": event["reason"],
        "updated_at": event["at"],
        "history": [event],
    }
    return issue_id, decision


def _migrate_legacy_state(
    existing_glossary: dict[str, Any] | None,
    existing_markdown: str | None,
) -> dict[str, Any]:
    state = _empty_state()
    state["markdown_notes"] = _manual_markdown_sections(existing_markdown)
    for key, raw_item in (existing_glossary or {}).items():
        if not isinstance(raw_item, dict):
            state["legacy_unverified"][str(key)] = {"raw_value": raw_item}
            continue
        sources = raw_item.get("sources", [])
        explicit_manual = isinstance(sources, list) and "manual" in {str(source) for source in sources}
        if explicit_manual:
            issue_id, decision = _legacy_decision(str(key), raw_item)
            state["decisions"][issue_id] = decision
        else:
            state["legacy_unverified"][str(key)] = raw_item
        known_fields = {"orig", "ru", "grup", "sex", "indices", "sources", "champ"}
        annotations = {name: value for name, value in raw_item.items() if name not in known_fields}
        if annotations:
            state["legacy_annotations"][str(key)] = annotations
    return state


def _validate_state(state: object, path: Path) -> dict[str, Any]:
    if not isinstance(state, dict):
        raise GlossaryStateError(f"Invalid glossary decision store {path}: expected an object")
    if state.get("schema_version") != GLOSSARY_STATE_SCHEMA_VERSION:
        raise GlossaryStateError(
            f"Unsupported glossary decision schema in {path}: {state.get('schema_version')!r}"
        )
    if not isinstance(state.get("decisions"), dict):
        raise GlossaryStateError(f"Invalid glossary decision store {path}: decisions must be an object")
    if not isinstance(state.get("component_decisions", {}), dict):
        raise GlossaryStateError(f"Invalid glossary decision store {path}: component_decisions must be an object")
    if not isinstance(state.get("legacy_unverified"), dict):
        raise GlossaryStateError(f"Invalid glossary decision store {path}: legacy_unverified must be an object")
    if not isinstance(state.get("orphaned_decisions", {}), dict):
        raise GlossaryStateError(f"Invalid glossary decision store {path}: orphaned_decisions must be an object")
    state.setdefault("orphaned_decisions", {})
    state.setdefault("component_decisions", {})
    if not isinstance(state.get("legacy_annotations"), dict):
        raise GlossaryStateError(f"Invalid glossary decision store {path}: legacy_annotations must be an object")
    if not isinstance(state.get("markdown_notes"), list):
        raise GlossaryStateError(f"Invalid glossary decision store {path}: markdown_notes must be a list")
    for issue_id, decision in state["decisions"].items():
        if not isinstance(issue_id, str) or not isinstance(decision, dict):
            raise GlossaryStateError(f"Invalid decision entry in {path}")
        if decision.get("action") not in DECISION_ACTIONS:
            raise GlossaryStateError(f"Invalid action for glossary decision {issue_id!r} in {path}")
        if not isinstance(decision.get("history"), list):
            raise GlossaryStateError(f"Invalid history for glossary decision {issue_id!r} in {path}")
    return state


def _replace_with_retry(src: Path | str, dst: Path | str, *, attempts: int = 12, base_delay: float = 0.02, max_delay: float = 0.25) -> None:
    """Atomically replace dst with src, retrying transient Windows sharing/access locks (WinError 5/32)."""
    import time
    delay = base_delay
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            winerror = getattr(exc, "winerror", None)
            if os.name == "nt" and winerror not in (None, 5, 32):
                raise
            if attempt + 1 >= attempts:
                raise
            time.sleep(delay)
            delay = min(max_delay, delay * 1.6)


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    try:
        if path.is_file() and path.read_text(encoding="utf-8") == serialized:
            return
    except (OSError, UnicodeDecodeError):
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(serialized)
            stream.flush()
            os.fsync(stream.fileno())
        _replace_with_retry(temporary_path, path)
    except Exception:
        try:
            temporary_path.unlink(missing_ok=True)
        finally:
            raise


def save_glossary_state(work_dir: Path, state: dict[str, Any]) -> None:
    state_path, marker_path = _state_paths(Path(work_dir))
    valid_state = _validate_state(state, state_path)
    _write_json_atomic(state_path, valid_state)
    marker = {
        "schema_version": GLOSSARY_STATE_SCHEMA_VERSION,
        "state_file": state_path.name,
        "initialized_at": valid_state.get("created_at") or _now_utc(),
    }
    _write_json_atomic(marker_path, marker)


def load_or_initialize_glossary_state(
    work_dir: Path,
    existing_glossary: dict[str, Any] | None,
    existing_markdown: str | None,
) -> dict[str, Any]:
    work_dir = Path(work_dir)
    state_path, marker_path = _state_paths(work_dir)
    if state_path.is_file():
        try:
            loaded = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GlossaryStateError(f"Cannot read glossary decision store {state_path}: {exc}") from exc
        valid = _validate_state(loaded, state_path)
        if not marker_path.is_file():
            _write_json_atomic(marker_path, {
                "schema_version": GLOSSARY_STATE_SCHEMA_VERSION,
                "state_file": state_path.name,
                "initialized_at": valid.get("created_at") or _now_utc(),
            })
        return valid
    if marker_path.exists():
        raise GlossaryStateError(
            f"Glossary decision store is missing at {state_path}. Restore it from backup before rebuilding the glossary."
        )
    migrated = _migrate_legacy_state(existing_glossary, existing_markdown)
    save_glossary_state(work_dir, migrated)
    return migrated


def apply_decision(
    state: dict[str, Any],
    *,
    issue_id: str,
    term: str,
    grup: str,
    champ: str,
    sex: str,
    action: str,
    translation: str | None,
    author: str,
    reason: str,
    scope: str = "",
    record_identities: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    if action not in DECISION_ACTIONS:
        raise GlossaryStateError(f"Invalid glossary decision action {action!r}")
    if action == "approve" and not str(translation or "").strip():
        raise GlossaryStateError("Decision action 'approve' requires a translation")
    if not author.strip() or not reason.strip():
        raise GlossaryStateError("Glossary decisions require a non-empty author and reason")
    expected_id = glossary_issue_id(term, grup=grup, champ=champ, sex=sex, scope=scope)
    if issue_id != expected_id:
        raise GlossaryStateError(f"Glossary issue ID does not match the supplied term and context: {issue_id}")

    decisions = dict(state.get("decisions", {}))
    previous = decisions.get(issue_id, {})
    event = {
        "action": action,
        "translation": str(translation or "") if action != "defer" else "",
        "author": author.strip(),
        "reason": reason.strip(),
        "at": _now_utc(),
    }
    history = list(previous.get("history", []))
    normalized_identities = [dict(item) for item in (record_identities or previous.get("record_identities", []))]
    same_decision = (
        all(previous.get(key) == value for key, value in event.items() if key != "at")
        and previous.get("record_identities", []) == normalized_identities
    )
    if same_decision:
        return state
    if not history or any(history[-1].get(key) != value for key, value in event.items() if key != "at"):
        history.append(event)
    decisions[issue_id] = {
        "issue_id": issue_id,
        "term": term,
        "term_key": normalize_glossary_text(term),
        "context": {"grup": grup, "champ": champ, "sex": sex, "scope": scope},
        **event,
        "history": history,
        "record_identities": normalized_identities,
    }
    changed = {**state, "decisions": decisions}
    if decisions != state.get("decisions", {}):
        changed["revision"] = int(state.get("revision", 0)) + 1
        changed["updated_at"] = event["at"]
    return _validate_state(changed, Path("glossary_decisions.json"))


def glossary_component_id(component: str) -> str:
    digest = hashlib.sha256(normalize_glossary_text(component).encode("utf-8")).hexdigest()[:20]
    return f"gcomponent_{digest}"


def apply_component_decision(
    state: dict[str, Any],
    *,
    component_id: str,
    component: str,
    action: str,
    translation: str | None,
    forms: list[str] | None,
    author: str,
    reason: str,
) -> dict[str, Any]:
    if action not in DECISION_ACTIONS:
        raise GlossaryStateError(f"Invalid component decision action {action!r}")
    if component_id != glossary_component_id(component):
        raise GlossaryStateError(f"Component ID does not match supplied phrase: {component_id}")
    if action == "approve" and not str(translation or "").strip():
        raise GlossaryStateError("Approving a component requires a translation")
    if not author.strip() or not reason.strip():
        raise GlossaryStateError("Component decisions require a non-empty author and reason")
    normalized_forms = list(dict.fromkeys(
        str(form).strip() for form in (forms or []) if str(form).strip()
    ))
    if action == "approve" and not normalized_forms:
        normalized_forms = [str(translation or "").strip()]
    decisions = dict(state.get("component_decisions", {}))
    previous = decisions.get(component_id, {})
    event = {
        "action": action,
        "translation": str(translation or "") if action != "defer" else "",
        "forms": normalized_forms if action == "approve" else [],
        "author": author.strip(),
        "reason": reason.strip(),
        "at": _now_utc(),
    }
    same = all(previous.get(key) == value for key, value in event.items() if key != "at")
    if same:
        return state
    history = list(previous.get("history", []))
    history.append(event)
    decisions[component_id] = {
        "component_id": component_id,
        "component": component,
        **event,
        "history": history,
    }
    changed = {**state, "component_decisions": decisions}
    changed["revision"] = int(state.get("revision", 0)) + 1
    changed["updated_at"] = event["at"]
    return _validate_state(changed, Path("glossary_decisions.json"))
