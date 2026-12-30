"""Auto-reuse of 100% exact approved entity repeats without agent calls (G04.12).

Uses a distinct source_kind='exact_repeat_auto' so reused rows never inflate
majority votes in glossary_auto_resolve.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from typing import Any

from translator.glossary_live import make_context_key, norm_term_key

_NUM_RE = re.compile(r'[+\-]?(?:\.\d+|\d+(?:[.,]\d+)?)%?', re.IGNORECASE)
_MARK_RE = re.compile(r'\[\[[A-Z]\d+\]\]|\{\{[A-Z]\d+\}\}|<<[A-Z]\d+>>')


def _is_safe_exact_match(orig: str, trans: str) -> bool:
    if not orig.strip() or not trans.strip():
        return False
    orig_marks = tuple(_MARK_RE.findall(orig))
    trans_marks = tuple(_MARK_RE.findall(trans))
    if orig_marks != trans_marks:
        return False
    orig_nums = tuple(_NUM_RE.findall(orig))
    trans_nums = tuple(_NUM_RE.findall(trans))
    if orig_nums and orig_nums != trans_nums:
        return False
    return True


def find_exact_repeat_candidates(
    conn: sqlite3.Connection,
    esps: list[Any],
    candidate_indices: list[int],
) -> list[dict[str, Any]]:
    """Return exact approved matches from glossary_live for untranslated entity indices."""
    # Preload unambiguous approved (term_key, context_key) -> translation
    rows = conn.execute(
        "SELECT term_key, context_key, translation FROM glossary_live WHERE status='approved'"
    ).fetchall()
    by_key: dict[tuple[str, str], set[str]] = {}
    for tk, ck, tr in rows:
        if tr and str(tr).strip():
            by_key.setdefault((str(tk), str(ck)), set()).add(str(tr).strip())
    unambiguous = {k: next(iter(vs)) for k, vs in by_key.items() if len(vs) == 1}
    if not unambiguous:
        return []

    matches: list[dict[str, Any]] = []
    for idx in candidate_indices:
        if not (0 <= int(idx) < len(esps)):
            continue
        e = esps[int(idx)]
        orig = (e.findtext('ORIGINAL') or '').strip()
        if not orig:
            continue
        comm = e.findtext('COMMENTAIRE') or ''
        sex = 'М' if 'Sex : Мужчина' in comm else ('Ж' if 'Sex : Женщина' in comm else '')
        tkey = norm_term_key(orig)
        ckey = make_context_key(e.findtext('GRUP') or '', e.findtext('CHAMP') or '', sex)
        trans = unambiguous.get((tkey, ckey))
        if not trans or not _is_safe_exact_match(orig, trans):
            continue
        matches.append({
            'idx': int(idx),
            'term': orig,
            'term_key': tkey,
            'context_key': ckey,
            'translation': trans,
            'orig_sha256': hashlib.sha256(orig.encode('utf-8')).hexdigest(),
        })
    return matches


def apply_exact_repeats(
    conn: sqlite3.Connection,
    matches: list[dict[str, Any]],
    *,
    created_at: str,
    chunk_by_idx: dict[int, str] | None = None,
    output_rel_by_idx: dict[int, str] | None = None,
) -> int:
    """Persist exact-repeat matches with source_kind='exact_repeat_auto' inside caller transaction."""
    applied = 0
    for m in matches:
        idx = int(m['idx'])
        existing = conn.execute('SELECT status FROM records WHERE idx=?', (idx,)).fetchone()
        if existing is not None and str(existing[0]) == 'validated':
            continue
        chunk = (chunk_by_idx or {}).get(idx, '')
        out_rel = (output_rel_by_idx or {}).get(idx, '')
        conn.execute(
            '''
            INSERT INTO records (
                idx, chunk, output_rel, status, translation, orig_sha256,
                attempts, last_error, warnings_json, source_kind, source_author, source_reason, updated_at
            ) VALUES (?, ?, ?, 'validated', ?, ?, 1, NULL, '[]', 'exact_repeat_auto', 'exact_reuse', 'approved_exact_repeat', ?)
            ON CONFLICT(idx) DO UPDATE SET
                status = 'validated',
                translation = excluded.translation,
                orig_sha256 = excluded.orig_sha256,
                last_error = NULL,
                source_kind = 'exact_repeat_auto',
                source_author = 'exact_reuse',
                source_reason = 'approved_exact_repeat',
                updated_at = excluded.updated_at
            ''',
            (idx, chunk, out_rel, m['translation'], m['orig_sha256'], created_at),
        )
        applied += 1
    return applied
