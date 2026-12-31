"""Lightweight, read-only quality diagnostics complementing ModQA (FINAL-01, FINAL-02, FINAL-04).

Never modifies translations and never replaces ModQA.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any

_TY_RE = re.compile(r"\b(ты|тебя|тебе|тобой|твой|твоя|твоё|твое|твои)\b", re.IGNORECASE)
_VY_RE = re.compile(r"\b(вы|вас|вам|вами|ваш|ваша|ваше|ваши)\b", re.IGNORECASE)


def _register_of(text: str) -> str | None:
    has_ty = bool(_TY_RE.search(text or ""))
    has_vy = bool(_VY_RE.search(text or ""))
    if has_ty and has_vy:
        return "mixed"
    if has_ty:
        return "ty"
    if has_vy:
        return "vy"
    return None


# --- FINAL-01: Speaker/addressee register consistency ---
def check_speaker_register_consistency(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flag unexplained ty/vy switches for the same (speaker, addressee) pair."""
    by_pair: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for ln in lines:
        speaker = str(ln.get("speaker") or "").strip()
        addressee = str(ln.get("addressee") or "").strip()
        if not speaker:
            continue
        reg = _register_of(str(ln.get("trad") or ""))
        if reg in ("ty", "vy"):
            by_pair[(speaker, addressee)].append({"id": ln.get("id"), "register": reg, "stage": ln.get("stage")})
    findings: list[dict[str, Any]] = []
    for (speaker, addressee), items in sorted(by_pair.items()):
        regs = {it["register"] for it in items}
        if len(regs) > 1:
            findings.append({
                "code": "register_switch",
                "speaker": speaker,
                "addressee": addressee,
                "registers": sorted(regs),
                "line_ids": [it["id"] for it in items],
            })
    return findings


# --- FINAL-02: Confirmed quest links extraction ---
def extract_confirmed_quest_links(records: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Group ONLY explicitly linked quest records by quest EDID (never guesses chronology)."""
    links: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        if str(rec.get("grup") or "").upper() not in ("QUST", "INFO", "DIAL"):
            continue
        quest = str(rec.get("quest") or "").strip()
        if not quest:
            continue
        links[quest].append({
            "id": rec.get("id"),
            "grup": str(rec.get("grup") or "").upper(),
            "champ": str(rec.get("champ") or "").upper(),
            "stage": rec.get("stage"),
            "confirmed": True,
        })
    return dict(sorted(links.items()))


# --- FINAL-04: Dialogue scene repetition / naturalness signals ---
def scan_dialogue_scene_signals(scenes: dict[str, list[dict[str, Any]]], *, repeat_threshold: int = 3) -> list[dict[str, Any]]:
    """Surface repeated identical translations inside one scene without flagging deliberate short exclamations."""
    signals: list[dict[str, Any]] = []
    for scene_id, rows in sorted(scenes.items()):
        counts: Counter[str] = Counter()
        for r in rows:
            txt = str(r.get("trad") or "").strip()
            if len(txt) >= 16:
                counts[txt] += 1
        repeated = [{"text": t, "count": c} for t, c in counts.items() if c >= repeat_threshold]
        if repeated:
            signals.append({"scene_id": scene_id, "code": "repeated_phrase", "items": repeated})
    return signals
