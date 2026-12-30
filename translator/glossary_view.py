"""Compact editorial GLOSSARY.md and separate reports/GLOSSARY_CONFLICTS.md generator (A01.7, G05.1-G05.8).

Markdown generated here is strictly human-facing (NEVER used for reverse data recovery).
All data comes from authoritative SQLite tables populated by translator.glossary_store.
"""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from translator.glossary_classifier import grup_label_ru

VIEW_MARKER = '<!-- glossary-view:2; complete-export:false -->'


def is_compact_glossary_view(md_text: str) -> bool:
    """Return True if Markdown carries the v2 compact-view marker (never a complete export) (G05.10)."""
    head = (md_text or '').lstrip()[:200]
    return 'glossary-view:2' in head and 'complete-export:false' in head

_REDUNDANT_CACHES = (
    'state/glossary_lookup.json',
    'state/glossary_source_records.json',
    'state/glossary_initialized.json',
)

_SECTION_GROUPS: list[tuple[str, frozenset[str]]] = [
    ('Персонажи', frozenset({'NPC_', 'CLAS'})),
    ('Фракции и организации', frozenset({'FACT'})),
    ('Локации', frozenset({'CELL', 'LCTN', 'WRLD'})),
    ('Задания', frozenset({'QUST'})),
    ('Оружие и броня', frozenset({'WEAP', 'ARMO', 'AMMO'})),
    ('Предметы и материалы', frozenset({'MISC', 'ALCH', 'FLOR', 'MSTT', 'STAT', 'CONT', 'PERK'})),
]

_NOTES_HEADING_RE = re.compile(r'(?ms)^## Заметки переводчика\s*\n.*$')


def _md_esc(text: str) -> str:
    return re.sub(r'\s+', ' ', (text or '').strip()).replace('|', '\\|').replace('<', '&lt;').replace('>', '&gt;')


def _extract_manual_notes(glossary_md_path: Path) -> str:
    if not glossary_md_path.is_file():
        return ''
    try:
        txt = glossary_md_path.read_text(encoding='utf-8')
    except OSError:
        return ''
    m = _NOTES_HEADING_RE.search(txt)
    return m.group(0).strip() if m else ''


def build_glossary_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    """Compute compact glossary summary metrics directly from SQLite (G05.11)."""
    terms_total = int(conn.execute('SELECT COUNT(*) FROM glossary_terms').fetchone()[0] or 0)
    tm_total = int(conn.execute('SELECT COUNT(*) FROM translation_memory').fetchone()[0] or 0)
    blocking = int(conn.execute('SELECT COUNT(*) FROM glossary_conflicts WHERE open=1 AND blocking=1').fetchone()[0] or 0)
    decisions = int(conn.execute('SELECT COUNT(*) FROM glossary_decisions').fetchone()[0] or 0)
    components = int(conn.execute('SELECT COUNT(*) FROM glossary_components').fetchone()[0] or 0)
    patterns = int(conn.execute('SELECT COUNT(*) FROM glossary_patterns').fetchone()[0] or 0)
    repeat_groups = int(
        conn.execute(
            'SELECT COUNT(*) FROM ('
            '  SELECT term_key FROM glossary_evidence GROUP BY term_key HAVING COUNT(DISTINCT idx) >= 2'
            ')'
        ).fetchone()[0]
        or 0
    )
    return {
        'markdown_view_version': 2,
        'terms_total': terms_total,
        'tm_total': tm_total,
        'repeat_groups': repeat_groups,
        'blocking_issues': blocking,
        'decisions_total': decisions,
        'components_total': components,
        'patterns_total': patterns,
    }


_BDD_GENERIC_VERBS = frozenset({
    'open', 'close', 'activate', 'take', 'read', 'examine', 'use', 'equip',
    'drop', 'eat', 'drink', 'sleep', 'sit', 'wait', 'talk', 'speak', 'search',
    'lock', 'unlock', 'pick', 'disarm', 'build', 'dig', 'donate', 'crawl',
})
_DEBUG_NOISE_RE = re.compile(r'\b(?:debug|test|dummy|temp|placeholder)\b', re.IGNORECASE)
_PART_SERIES_RE = re.compile(r'^part\s+', re.IGNORECASE)
EDITORIAL_MIN_SCORE = 25


def score_editorial_term(
    term: str,
    *,
    grup: str = '',
    occurrences: int = 1,
    is_manual: bool = False,
    is_component: bool = False,
    is_series: bool = False,
) -> int:
    """Compute editorial usefulness score for GLOSSARY.md inclusion (G05.6, G05.7)."""
    t = (term or '').strip()
    tl = t.casefold()
    g = (grup or '').strip().upper()
    if not t:
        return -100
    if _DEBUG_NOISE_RE.search(t):
        return -100
    score = 0
    if is_manual:
        score += 100
    if g == 'NPC_':
        score += 40
    elif g == 'FACT':
        score += 40
    elif g in ('CELL', 'LCTN', 'WRLD'):
        score += 35
    elif g in ('QUST', 'WEAP', 'ARMO', 'CLAS'):
        score += 25
    elif g in ('MISC', 'ALCH', 'FLOR', 'MSTT', 'PERK', 'AMMO'):
        score += 15
    if occurrences >= 5:
        score += 10
    if is_component:
        score += 10
    if tl in _BDD_GENERIC_VERBS:
        score -= 40
    if is_series or (g == 'HDPT' and _PART_SERIES_RE.match(t)):
        score -= 40
    return score


def should_include_in_glossary_md(
    term: str,
    *,
    grup: str = '',
    occurrences: int = 1,
    is_manual: bool = False,
    is_component: bool = False,
    is_series: bool = False,
) -> bool:
    """Return True if a term belongs in the main compact editorial GLOSSARY.md (G05.6-G05.8)."""
    if is_manual:
        return True
    return score_editorial_term(
        term,
        grup=grup,
        occurrences=occurrences,
        is_manual=is_manual,
        is_component=is_component,
        is_series=is_series,
    ) >= EDITORIAL_MIN_SCORE


def render_glossary_markdown(
    conn: sqlite3.Connection,
    *,
    title: str = 'Глоссарий перевода',
    manual_notes: str = '',
    max_per_section: int = 250,
) -> str:
    """Render compact human-readable GLOSSARY.md with zero idx/EDID/homonym noise (A01.7, G05.2-G05.4)."""
    summary = build_glossary_summary(conn)
    lines: list[str] = [
        VIEW_MARKER,
        f'# {title}',
        '',
        'Основные имена, названия и канонические термины русского перевода.',
        'Техническая трассировка (`idx`, `EDID`, `FormID`) хранится в `state/project.sqlite` и доступна через `glossary-lookup --evidence`.',
        '',
        '| Показатель | Значение |',
        '|---|---:|',
        f"| Терминов в базе | {summary['terms_total']} |",
        f"| Описаний в памяти переводов (TM) | {summary['tm_total']} |",
        f"| Групп повторов (×N) | {summary['repeat_groups']} |",
        f"| Утверждённых решений | {summary['decisions_total']} |",
        f"| Требуют проверки | {summary['blocking_issues']} |",
        '',
    ]
    if summary['blocking_issues'] > 0:
        lines.extend(['[Открыть список конфликтов](reports/GLOSSARY_CONFLICTS.md)', ''])

    # Load canonical non-TM glossary entries with single unambiguous translation + unique idx count
    rows = conn.execute(
        '''
        SELECT t.term, t.term_key, v.translation, c.grup, c.sex,
               COUNT(DISTINCT e.idx) AS occ
        FROM glossary_terms t
        JOIN glossary_variants v ON v.term_key = t.term_key
        LEFT JOIN glossary_contexts c ON c.context_key = v.context_key
        LEFT JOIN glossary_evidence e ON e.term_key = t.term_key AND e.context_key = v.context_key
        WHERE t.bucket = 'glossary'
        GROUP BY t.term_key, v.context_key, v.translation
        ORDER BY occ DESC, t.term COLLATE NOCASE
        '''
    ).fetchall()

    # Group by term_key to separate single-meaning terms, confirmed gender pairs, and context variants
    by_term: dict[str, list[tuple[str, str, str, int]]] = {}
    for term, _tkey, tr, grup, sex, occ in rows:
        by_term.setdefault(str(term), []).append((str(tr), str(grup or '').upper(), str(sex or '').upper(), int(occ or 0)))

    buckets: dict[str, list[tuple[str, str, int]]] = {name: [] for name, _ in _SECTION_GROUPS}
    context_variants: list[tuple[str, str, str]] = []
    gender_variants: list[tuple[str, str, str]] = []
    for term, entries in by_term.items():
        distinct_trs = sorted({e[0] for e in entries})
        if len(distinct_trs) >= 2:
            # Skip open blocking conflicts (they live in reports/GLOSSARY_CONFLICTS.md)
            is_blk = conn.execute(
                'SELECT 1 FROM glossary_conflicts c JOIN glossary_terms t ON t.term_key=c.term_key '
                'WHERE t.term=? AND c.open=1 AND c.blocking=1 LIMIT 1',
                (term,),
            ).fetchone()
            if is_blk is not None:
                continue
            male_trs = sorted({tr for tr, _g, sx, _o in entries if sx in ('М', 'M', 'MALE')})
            female_trs = sorted({tr for tr, _g, sx, _o in entries if sx in ('Ж', 'F', 'FEMALE')})
            if len(male_trs) == 1 and len(female_trs) == 1:
                gender_variants.append((term, male_trs[0], female_trs[0]))
                continue
            for tr, grup, _sx, _occ_i in entries:
                context_variants.append((term, tr, grup_label_ru(grup)))
            continue
        tr = entries[0][0]
        grup = entries[0][1]
        total_occ = max(1, sum(e[3] for e in entries))
        # G05.6-G05.8: exclude generic BDD verbs, debug/test rows, and Part/HDPT auto-series from main editorial MD
        if not should_include_in_glossary_md(term, grup=grup, occurrences=total_occ):
            continue
        placed = False
        for sec_name, grups in _SECTION_GROUPS:
            if grup in grups:
                buckets[sec_name].append((term, tr, total_occ))
                placed = True
                break
        if not placed:
            buckets['Предметы и материалы'].append((term, tr, total_occ))

    for sec_name, _ in _SECTION_GROUPS:
        items = buckets[sec_name]
        if not items:
            continue
        lines.extend([f'## {sec_name}', '', '| Оригинал | Перевод | Вхождений |', '|---|---|---:|'])
        for term, tr, occ in items[:max_per_section]:
            lines.append(f'| {_md_esc(term)} | {_md_esc(tr)} | {occ} |')
        if len(items) > max_per_section:
            lines.append(f'\n*…и ещё {len(items) - max_per_section} записей в `state/project.sqlite`.*')
        lines.append('')

    if gender_variants:
        lines.extend(['## Варианты по полу', '', '| Оригинал | Мужской | Женский |', '|---|---|---|'])
        for term, m_tr, f_tr in gender_variants[:max_per_section]:
            lines.append(f'| {_md_esc(term)} | {_md_esc(m_tr)} | {_md_esc(f_tr)} |')
        lines.append('')

    if context_variants:
        lines.extend(['## Контекстные значения', '', '| Оригинал | Перевод | Применение |', '|---|---|---|'])
        for term, tr, ctx_lbl in context_variants[:max_per_section]:
            lines.append(f'| {_md_esc(term)} | {_md_esc(tr)} | {_md_esc(ctx_lbl)} |')
        lines.append('')

    # G05.8: approved components table (instead of dumping thousands of series combinations)
    comp_rows = conn.execute(
        "SELECT source_text, translation FROM glossary_components WHERE status='approved' ORDER BY source_text COLLATE NOCASE"
    ).fetchall()
    if comp_rows:
        lines.extend(['## Утверждённые компоненты', '', '| Компонент | Перевод |', '|---|---|'])
        for c_src, c_tr in comp_rows[:max_per_section]:
            lines.append(f'| {_md_esc(str(c_src))} | {_md_esc(str(c_tr))} |')
        lines.append('')

    if manual_notes:
        lines.extend([manual_notes, ''])

    return '\n'.join(lines).rstrip() + '\n'


def render_conflicts_markdown(conn: sqlite3.Connection) -> str:
    """Render reports/GLOSSARY_CONFLICTS.md with ONLY unresolved blocking conflicts (G05.4)."""
    rows = conn.execute(
        '''
        SELECT t.term, t.term_key, c.context_key, c.classification, ctx.grup
        FROM glossary_conflicts c
        JOIN glossary_terms t ON t.term_key = c.term_key
        LEFT JOIN glossary_contexts ctx ON ctx.context_key = c.context_key
        WHERE c.open=1 AND c.blocking=1
        ORDER BY ctx.grup, t.term COLLATE NOCASE
        '''
    ).fetchall()
    lines: list[str] = [
        '# Конфликты глоссария',
        '',
        'В этот отчёт попадают **только** открытые блокирующие противоречия (без повторов и разрешённых записей).',
        '',
        f'Всего требуют решения: **{len(rows)}**.',
        '',
    ]
    if not rows:
        lines.append('Открытых блокирующих конфликтов нет.')
        return '\n'.join(lines) + '\n'

    by_label: dict[str, list[tuple[str, list[str], str]]] = {}
    for term, tkey, ckey, cls, grup in rows:
        vrows = conn.execute(
            'SELECT DISTINCT translation FROM glossary_variants WHERE term_key=? AND context_key=? ORDER BY translation',
            (tkey, ckey),
        ).fetchall()
        trs = [str(v[0]) for v in vrows if str(v[0]).strip()]
        lbl = grup_label_ru(str(grup or ''))
        by_label.setdefault(lbl, []).append((str(term), trs, str(cls)))

    lines.extend(['| Категория | Требуют решения |', '|---|---:|'])
    for lbl, items in sorted(by_label.items(), key=lambda x: -len(x[1])):
        lines.append(f'| {_md_esc(lbl)} | {len(items)} |')
    lines.append('')

    for lbl, items in sorted(by_label.items(), key=lambda x: -len(x[1])):
        lines.extend([f'## {_md_esc(lbl)}', '', '| Оригинал | Варианты | Тип |', '|---|---|---|'])
        for term, trs, cls in items:
            v_str = ' / '.join(_md_esc(t) for t in trs) if trs else '—'
            lines.append(f'| {_md_esc(term)} | {v_str} | {_md_esc(cls)} |')
        lines.append('')
    return '\n'.join(lines).rstrip() + '\n'


def publish_glossary_views(
    conn: sqlite3.Connection,
    work_dir: Path,
    *,
    title: str = 'Глоссарий перевода',
    write_full: bool = False,
) -> dict[str, Any]:
    """Atomically publish GLOSSARY.md, reports/GLOSSARY_CONFLICTS.md, and reports/glossary_summary.json."""
    work_dir = Path(work_dir)
    reports_dir = work_dir / 'reports'
    reports_dir.mkdir(parents=True, exist_ok=True)
    md_path = work_dir / 'GLOSSARY.md'
    notes = _extract_manual_notes(md_path)

    glossary_md = render_glossary_markdown(conn, title=title, manual_notes=notes)
    conflicts_md = render_conflicts_markdown(conn)
    summary = build_glossary_summary(conn)

    targets: list[tuple[Path, str]] = [
        (md_path, glossary_md),
        (reports_dir / 'GLOSSARY_CONFLICTS.md', conflicts_md),
        (reports_dir / 'glossary_summary.json', json.dumps(summary, ensure_ascii=False, indent=2) + '\n'),
    ]
    if write_full:
        targets.append((reports_dir / 'GLOSSARY_FULL.md', render_glossary_markdown(conn, title=title + ' (полный)', manual_notes=notes, max_per_section=100000)))
    for target, content in targets:
        tmp = target.with_suffix(target.suffix + '.tmp')
        tmp.write_text(content, encoding='utf-8')
        tmp.replace(target)

    return {
        'ok': True,
        'glossary_md': str(md_path),
        'glossary_md_bytes': md_path.stat().st_size,
        'conflicts_md': str(reports_dir / 'GLOSSARY_CONFLICTS.md'),
        'summary': summary,
    }


def prune_redundant_caches(work_dir: Path, *, dry_run: bool = True) -> dict[str, Any]:
    """Remove derived JSON caches superseded by migrated SQLite tables (A01.8)."""
    work_dir = Path(work_dir)
    db_path = work_dir / 'state' / 'project.sqlite'
    if not db_path.is_file():
        return {'ok': False, 'error': 'missing project.sqlite', 'candidates': []}

    conn = sqlite3.connect(str(db_path), timeout=10.0)
    try:
        from translator.migrations.runner import CURRENT_SCHEMA_VERSION, get_schema_version
        ver = get_schema_version(conn)
        if ver < CURRENT_SCHEMA_VERSION:
            return {'ok': False, 'error': f'schema version {ver} < {CURRENT_SCHEMA_VERSION}; run glossary-migrate first', 'candidates': []}
        term_cnt = int(conn.execute('SELECT COUNT(*) FROM glossary_terms').fetchone()[0] or 0)
        if term_cnt == 0:
            return {'ok': True, 'dry_run': dry_run, 'candidates': [], 'removed': [], 'note': 'glossary_terms empty; keeping caches'}
    finally:
        conn.close()

    candidates: list[str] = []
    removed: list[str] = []
    freed_bytes = 0
    for rel in _REDUNDANT_CACHES:
        fp = work_dir / Path(rel)
        if fp.is_file():
            sz = fp.stat().st_size
            candidates.append(rel)
            if not dry_run:
                fp.unlink()
                removed.append(rel)
                freed_bytes += sz
    return {'ok': True, 'dry_run': dry_run, 'candidates': candidates, 'removed': removed, 'freed_bytes': freed_bytes}
