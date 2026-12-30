"""Deterministic safe auto-resolver for open glossary conflicts (with --dry-run)."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from translator.glossary_state import (
    apply_decision,
    load_or_initialize_glossary_state,
    save_glossary_state,
)

# G04.5: Preserve signs (+/-), leading decimals (.303), and attached units/percent (10%, 10mm)
_NUMBERS_RE = re.compile(
    r'(?<![A-Za-zА-Яа-яЁё\d])[+\-]?(?:\.\d+|\d+(?:[.,]\d+)?)(?:%|mm|cm|m|kg|g|s|x|мм|см|м|кг|г|с|х)?(?![A-Za-zА-Яа-яЁё\d])',
    re.IGNORECASE,
)
_MARKERS_RE = re.compile(r'\[\[[A-Z]\d+\]\]|\{\{[A-Z]\d+\}\}|<<[A-Z]\d+>>')
# G04.5: Russian words where е vs ё changes meaning (must NOT be auto-merged as surface_duplicate)
_YO_MINIMAL_PAIRS = frozenset({
    'все', 'всё', 'небо', 'нёбо', 'мел', 'мёл', 'падеж', 'падёж',
    'передохнем', 'передохнём', 'осел', 'осёл', 'узнаем', 'узнаём',
    'совершенный', 'совершённый', 'ведро', 'вёдро', 'села', 'сёла',
})
_WORD_RE = re.compile(r'[A-Za-zА-Яа-яЁё]+')


def _has_yo_meaning_diff(variants: list[str]) -> bool:
    """Return True if variants differ in е/ё inside a known semantic minimal pair."""
    folded = [v.lower() for v in variants]
    if len(set(folded)) <= 1:
        return False
    yo_stripped = {v.replace('ё', 'е') for v in folded}
    if len(yo_stripped) != 1:
        return False
    # Differ only in е vs ё: check word pairs
    word_lists = [_WORD_RE.findall(v) for v in folded]
    if len({len(wl) for wl in word_lists}) != 1:
        return False
    for pos in range(len(word_lists[0])):
        col = {wl[pos] for wl in word_lists}
        if len(col) > 1 and (col & _YO_MINIMAL_PAIRS):
            return True
    return False


def _canon_key(text: str) -> str:
    s = re.sub(r'\s+', ' ', (text or '').strip()).lower()
    s = s.replace('ё', 'е')
    return s.rstrip('.').strip()


def _hdpt_sep_key(text: str) -> str:
    # G02.8: normalize HDPT separator style (', ' vs ': ') + capitalization after separator
    s = re.sub(r'\s*[,:]\s*', ': ', (text or '').strip()).lower()
    return s.replace('ё', 'е').rstrip('.').strip()


def _record_sources(variant: dict[str, Any]) -> set[str]:
    sources: set[str] = set()
    for rec in variant.get('records', []):
        if not isinstance(rec, dict):
            continue
        src = str(rec.get('source') or '').strip().lower()
        if src:
            sources.add(src)
        for ev in (rec.get('source_evidence') or []):
            if isinstance(ev, dict):
                sk = str(ev.get('source_kind') or '').strip().lower()
                if sk:
                    sources.add(sk)
    return sources


def _collect_identities(conflict: dict[str, Any]) -> list[dict[str, str]]:
    identities: list[dict[str, str]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for variant in conflict.get('variants', []):
        for record in variant.get('records', []):
            if not isinstance(record, dict) or not record.get('edid'):
                continue
            ident = {
                'grup': str(record.get('grup') or '').strip().upper(),
                'edid': str(record.get('edid') or '').strip().casefold(),
                'champ': str(record.get('champ') or '').strip().upper(),
                'index': str(record.get('index') or '').strip(),
            }
            key = tuple(ident.values())
            if key not in seen:
                seen.add(key)
                identities.append(ident)
    return identities


# G03.4: Explicit quote-style policy by object category (FACT/NPC_/WEAP/OMOD/HDPT/...)
QUOTE_REPLACE_ALLOWED_GRUPS = frozenset({'FACT', 'QUST', 'BOOK', 'NOTE', 'TERM', 'CELL', 'LCTN', 'WRLD'})
QUOTE_SEMANTIC_GRUPS = frozenset({'NPC_', 'WEAP', 'ARMO', 'OMOD', 'HDPT', 'MISC', 'ALCH'})


def quote_policy_for_grup(grup: str) -> str:
    """Return 'replace_ascii_to_guillemets', 'preserve_exact', or 'review' for a GRUP (G03.4)."""
    g = (grup or '').strip().upper()
    if g in QUOTE_REPLACE_ALLOWED_GRUPS:
        return 'replace_ascii_to_guillemets'
    if g in QUOTE_SEMANTIC_GRUPS:
        return 'preserve_exact'
    return 'review'


def choose_safe_resolution(
    conflict: dict[str, Any],
    *,
    min_ratio: float = 0.70,
    min_total: int = 3,
    allow_majority: bool = False,
) -> tuple[str | None, str]:
    """Return (chosen_ru, reason) if safely auto-resolvable, else (None, skip_reason)."""
    variants = [v for v in conflict.get('variants', []) if isinstance(v, dict) and str(v.get('ru') or '').strip()]
    if len(variants) < 2:
        return None, 'fewer_than_two_variants'

    term = str(conflict.get('term') or '')
    counts = [(len(v.get('records', [])), str(v['ru']), v) for v in variants]
    counts.sort(key=lambda x: (-x[0], -int(x[1][:1].isupper()), len(x[1])))
    total = sum(c for c, _, _ in counts)

    # G02.6 / G04.5 Unified safety filter BEFORE any auto-resolve rule:
    # never auto-merge variants that differ in signed numbers, decimals, percents, units, or markers.
    nums_set = {tuple(m.lower() for m in _NUMBERS_RE.findall(ru)) for _, ru, _ in counts}
    marks_set = {tuple(_MARKERS_RE.findall(ru)) for _, ru, _ in counts}
    if len(nums_set) != 1 or len(marks_set) != 1:
        return None, 'blocked_by_numbers_or_markers'
    term_marks = tuple(_MARKERS_RE.findall(term))
    if term_marks and any(tuple(_MARKERS_RE.findall(ru)) != term_marks for _, ru, _ in counts):
        return None, 'blocked_by_numbers_or_markers'

    # G04.4: protect both manual and manual_review decisions from being overridden by majority/other rules
    from translator.glossary_review_batch import classify_conflict
    _cat, _ = classify_conflict(conflict)
    if _cat == 'manual_conflict':
        return None, 'manual_conflict_protected'

    # Rule 1: Official manual / BDD evidence priority
    manual_vs = [(c, ru) for c, ru, v in counts if _record_sources(v) & {'manual', 'manual_review'}]
    if len(manual_vs) == 1:
        return manual_vs[0][1], 'manual_priority'
    if len(manual_vs) > 1:
        return None, 'manual_conflict_protected'

    bdd_vs = [(c, ru) for c, ru, v in counts if 'bdd' in _record_sources(v)]
    if len(bdd_vs) == 1 and not manual_vs:
        return bdd_vs[0][1], 'bdd_priority'

    # Rule 2: Surface-only duplicates (case / spaces / trailing period / safe е vs ё)
    canon_keys = {_canon_key(ru) for _, ru, _ in counts}
    if len(canon_keys) == 1:
        # G04.5: refuse to auto-merge semantic е/ё minimal pairs like Все/Всё
        if _has_yo_meaning_diff([ru for _, ru, _ in counts]):
            return None, 'blocked_by_yo_meaning'
        # Prefer stripped version matching term capitalization and without extra trailing period
        def _score(item: tuple[int, str, dict[str, Any]]) -> tuple[int, int, int, int]:
            c, ru, _ = item
            stripped_ok = int(ru == ru.strip())
            cap_match = int(bool(term[:1].isupper()) == bool(ru.strip()[:1].isupper()))
            no_extra_dot = int(not (ru.strip().endswith('.') and not term.strip().endswith('.')))
            return (stripped_ok, c, cap_match, no_extra_dot)
        best = max(counts, key=_score)
        return best[1].strip(), 'surface_duplicate'

    # Rule 2b (G02.8, G02.23): HDPT separator-only duplicate (', ' vs ': '), gated by game profile
    grup = str((conflict.get('context') or {}).get('grup') or '').upper()
    if grup == 'HDPT':
        try:
            from translator.glossary_profile import GLOSSARY_PROFILE
            _hdpt_enabled = bool((GLOSSARY_PROFILE.get('series_rules') or {}).get('hdpt_separator'))
        except ImportError:
            _hdpt_enabled = False
        if _hdpt_enabled:
            sep_keys = {_hdpt_sep_key(ru) for _, ru, _ in counts}
            if len(sep_keys) == 1:
                best = max(counts, key=lambda x: (int(': ' in x[1]), x[0], -len(x[1])))
                return best[1].strip(), 'hdpt_separator_duplicate'

    # Rule 3 (G04.4b): Clear majority defaults to RECOMMENDATION ONLY (never auto-approves semantic synonyms)
    top_count, top_ru, _ = counts[0]
    if total >= min_total and top_count >= 2 and (top_count / total) >= min_ratio:
        if allow_majority:
            return top_ru, f'clear_majority:{top_count}/{total}'
        return None, f'recommend_majority:{top_count}/{total}:{top_ru}'

    return None, 'ambiguous'


def auto_resolve_conflicts(
    work_dir: Path,
    *,
    dry_run: bool = True,
    min_ratio: float = 0.70,
    min_total: int = 3,
    author: str = 'auto_resolve',
    allow_majority: bool = False,
) -> dict[str, Any]:
    """Preview or apply safe deterministic resolutions to open glossary conflicts."""
    work_dir = Path(work_dir)
    conflicts_path = work_dir / 'glossary_conflicts.json'
    if not conflicts_path.is_file():
        return {'ok': False, 'error': f'missing {conflicts_path}'}

    conflicts = json.loads(conflicts_path.read_text(encoding='utf-8'))
    open_conflicts = [c for c in conflicts if isinstance(c, dict) and c.get('open') is True]

    resolved: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    by_reason: dict[str, int] = {}

    for c in open_conflicts:
        chosen, reason = choose_safe_resolution(
            c, min_ratio=min_ratio, min_total=min_total, allow_majority=allow_majority
        )
        by_reason[reason.split(':')[0]] = by_reason.get(reason.split(':')[0], 0) + 1
        if chosen is not None:
            resolved.append({
                'issue_id': c.get('issue_id'),
                'term': c.get('term'),
                'chosen': chosen,
                'reason': reason,
                '_conflict': c,
            })
        else:
            skipped.append({
                'issue_id': c.get('issue_id'),
                'term': c.get('term'),
                'reason': reason,
                'variants': [v.get('ru') for v in c.get('variants', [])],
            })

    if not dry_run and resolved:
        glossary_path = work_dir / 'glossary.json'
        markdown_path = work_dir / 'GLOSSARY.md'
        existing_glossary = json.loads(glossary_path.read_text(encoding='utf-8')) if glossary_path.is_file() else {}
        existing_markdown = markdown_path.read_text(encoding='utf-8') if markdown_path.is_file() else None
        state = load_or_initialize_glossary_state(work_dir, existing_glossary, existing_markdown)
        for item in resolved:
            c = item['_conflict']
            ctx = c.get('context') or {}
            state = apply_decision(
                state,
                issue_id=str(item['issue_id']),
                term=str(c.get('term') or ''),
                grup=str(ctx.get('grup') or ''),
                champ=str(ctx.get('champ') or ''),
                sex=str(ctx.get('sex') or ''),
                scope=str(ctx.get('scope') or ''),
                action='approve',
                translation=item['chosen'],
                author=author,
                reason=f"auto:{item['reason']}",
                record_identities=_collect_identities(c),
            )
        save_glossary_state(work_dir, state)

    return {
        'ok': True,
        'work': str(work_dir),
        'dry_run': dry_run,
        'open_total': len(open_conflicts),
        'resolved_count': len(resolved),
        'skipped_count': len(skipped),
        'by_reason': by_reason,
        'sample_resolved': [{k: v for k, v in r.items() if k != '_conflict'} for r in resolved[:10]],
        'sample_skipped': skipped[:10],
    }
