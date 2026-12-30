"""Single-source-of-truth SQLite glossary store, importer, lookup, and clean exporter (A01.2, A01.5, A01.6)."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from translator.glossary_classifier import (
    classify_bucket,
    classify_conflict_record,
    grup_label_ru,
)
from translator.glossary_live import make_context_key, norm_term_key
from translator.migrations.runner import run_migrations


def import_legacy_glossary_to_sqlite(conn: sqlite3.Connection, work_dir: Path) -> dict[str, Any]:
    """Idempotently import existing JSON artifacts into authoritative SQLite tables (A01.2).

    Never modifies or deletes any existing files in work_dir.
    """
    work_dir = Path(work_dir)
    mig_res = run_migrations(conn, work_dir, backup=True)
    now = datetime.now(timezone.utc).isoformat()

    counts = {
        'terms': 0,
        'tm': 0,
        'variants': 0,
        'evidence': 0,
        'conflicts_real': 0,
        'decisions': 0,
        'components': 0,
    }

    conn.execute('BEGIN IMMEDIATE')
    try:
        # 1. Import decisions from state/glossary_decisions.json
        dec_path = work_dir / 'state' / 'glossary_decisions.json'
        if dec_path.is_file():
            gstate = json.loads(dec_path.read_text(encoding='utf-8'))
            raw_decs = gstate.get('decisions') if isinstance(gstate, dict) else None
            if isinstance(raw_decs, dict):
                for iid, d in raw_decs.items():
                    if not isinstance(d, dict):
                        continue
                    ctx = d.get('context') if isinstance(d.get('context'), dict) else {}
                    tkey = norm_term_key(str(d.get('term') or ''))
                    ckey = make_context_key(
                        str(ctx.get('grup') or d.get('grup') or ''),
                        str(ctx.get('champ') or d.get('champ') or ''),
                        str(ctx.get('sex') or d.get('sex') or ''),
                    )
                    conn.execute(
                        'INSERT INTO glossary_decisions (issue_id, term_key, context_key, action, translation, author, reason, updated_at) '
                        'VALUES (?, ?, ?, ?, ?, ?, ?, ?) '
                        'ON CONFLICT(issue_id) DO UPDATE SET '
                        'action=excluded.action, translation=excluded.translation, author=excluded.author, '
                        'reason=excluded.reason, updated_at=excluded.updated_at',
                        (
                            str(iid),
                            tkey,
                            ckey,
                            str(d.get('action') or 'defer'),
                            str(d.get('translation') or ''),
                            str(d.get('author') or ''),
                            str(d.get('reason') or ''),
                            str(d.get('updated_at') or now),
                        ),
                    )
                    counts['decisions'] += 1

        # 2. Import glossary_conflicts.json -> terms, contexts, variants, evidence, REAL conflicts only
        seen_real_iids: set[str] = set()
        cp = work_dir / 'glossary_conflicts.json'
        if cp.is_file():
            conflicts = json.loads(cp.read_text(encoding='utf-8'))
            if isinstance(conflicts, list):
                for c in conflicts:
                    if not isinstance(c, dict):
                        continue
                    term = str(c.get('term') or '').strip()
                    if not term:
                        continue
                    tkey = norm_term_key(term)
                    ctx = c.get('context') if isinstance(c.get('context'), dict) else {}
                    grup = str(ctx.get('grup') or '').strip().upper()
                    champ = str(ctx.get('champ') or '').strip().upper()
                    sex = str(ctx.get('sex') or '').strip().upper()
                    ckey = make_context_key(grup, champ, sex)
                    info = classify_conflict_record(c)
                    bucket = classify_bucket(term, grup, champ)

                    conn.execute(
                        'INSERT OR IGNORE INTO glossary_contexts (context_key, grup, champ, sex, scope, label_ru) '
                        'VALUES (?, ?, ?, ?, ?, ?)',
                        (ckey, grup, champ, sex, str(ctx.get('scope') or ''), grup_label_ru(grup)),
                    )
                    conn.execute(
                        'INSERT INTO glossary_terms (term_key, term, bucket, category, visibility, status, updated_at) '
                        'VALUES (?, ?, ?, ?, ?, ?, ?) '
                        'ON CONFLICT(term_key) DO UPDATE SET '
                        'category=CASE WHEN excluded.blocking_flag=1 THEN excluded.category ELSE glossary_terms.category END'
                        if False else
                        'INSERT OR IGNORE INTO glossary_terms (term_key, term, bucket, category, visibility, status, updated_at) '
                        'VALUES (?, ?, ?, ?, ?, ?, ?)',
                        (
                            tkey,
                            term,
                            bucket,
                            info['classification'],
                            'review' if info['blocking'] else ('reference' if bucket == 'glossary' else 'technical'),
                            'approved' if not info['open'] else 'provisional',
                            now,
                        ),
                    )
                    counts['terms'] += 1

                    # Store strictly real conflicts in glossary_conflicts; close ones resolved since last import
                    _iid = str(c.get('issue_id') or '')
                    if info['open'] and info['blocking']:
                        conn.execute(
                            'INSERT INTO glossary_conflicts (issue_id, term_key, context_key, classification, blocking, open, updated_at) '
                            'VALUES (?, ?, ?, ?, 1, 1, ?) '
                            'ON CONFLICT(issue_id) DO UPDATE SET '
                            'classification=excluded.classification, blocking=1, open=1, updated_at=excluded.updated_at',
                            (_iid, tkey, ckey, info['classification'], now),
                        )
                        counts['conflicts_real'] += 1
                        seen_real_iids.add(_iid)
                    elif _iid:
                        conn.execute(
                            'UPDATE glossary_conflicts SET open=0, blocking=0, updated_at=? WHERE issue_id=? AND open=1',
                            (now, _iid),
                        )

                    for v in c.get('variants', []):
                        if not isinstance(v, dict):
                            continue
                        ru = str(v.get('ru') or '').strip()
                        if not ru:
                            continue
                        conn.execute(
                            'INSERT OR IGNORE INTO glossary_variants (term_key, context_key, translation, status, source_best, updated_at) '
                            'VALUES (?, ?, ?, ?, ?, ?)',
                            (tkey, ckey, ru, 'provisional', 'entity_output', now),
                        )
                        counts['variants'] += 1
                        if bucket == 'tm':
                            conn.execute(
                                'INSERT OR IGNORE INTO translation_memory (source_key, context_key, source_text, translation, source_kind, updated_at) '
                                'VALUES (?, ?, ?, ?, ?, ?)',
                                (tkey, ckey, term, ru, 'entity_output', now),
                            )
                            counts['tm'] += 1
                        for r in v.get('records', []):
                            if not isinstance(r, dict) or not str(r.get('idx', '')).isdecimal():
                                continue
                            src = str(r.get('source') or 'entity_output')
                            cur = conn.execute(
                                'INSERT OR IGNORE INTO glossary_evidence '
                                '(term_key, context_key, idx, edid, form_id, translation, source, chunk, status, created_at) '
                                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                                (
                                    tkey,
                                    ckey,
                                    int(r['idx']),
                                    str(r.get('edid') or ''),
                                    str(r.get('form_id') or r.get('id') or ''),
                                    ru,
                                    src,
                                    str(r.get('source_file') or r.get('chunk') or ''),
                                    'approved' if not info['open'] else 'provisional',
                                    now,
                                ),
                            )
                            counts['evidence'] += int(cur.rowcount or 0)
                # Close any previously-open conflict that is no longer present as an open blocking conflict
                if seen_real_iids:
                    _ph = ','.join('?' for _ in seen_real_iids)
                    conn.execute(
                        f'UPDATE glossary_conflicts SET open=0, blocking=0, updated_at=? '
                        f'WHERE open=1 AND issue_id NOT IN ({_ph})',
                        (now, *seen_real_iids),
                    )
                else:
                    conn.execute(
                        'UPDATE glossary_conflicts SET open=0, blocking=0, updated_at=? WHERE open=1',
                        (now,),
                    )

        # 3. Import glossary_components.json
        comp_path = work_dir / 'glossary_components.json'
        if comp_path.is_file():
            comps = json.loads(comp_path.read_text(encoding='utf-8'))
            if isinstance(comps, list):
                for comp in comps:
                    if not isinstance(comp, dict):
                        continue
                    cid = str(comp.get('component_id') or comp.get('source') or '').strip()
                    src_t = str(comp.get('source') or comp.get('term') or '').strip()
                    if not cid or not src_t:
                        continue
                    conn.execute(
                        'INSERT OR IGNORE INTO glossary_components (component_id, source_text, translation, forms_json, status, updated_at) '
                        'VALUES (?, ?, ?, ?, ?, ?)',
                        (
                            cid,
                            src_t,
                            str(comp.get('translation') or ''),
                            json.dumps(comp.get('forms') or [], ensure_ascii=False),
                            str(comp.get('status') or 'candidate'),
                            now,
                        ),
                    )
                    counts['components'] += 1

        conn.commit()
    except Exception:
        conn.rollback()
        raise

    return {'ok': True, 'migration': mig_res, 'counts': counts}


def lookup_term_in_sqlite(
    conn: sqlite3.Connection,
    term: str,
    *,
    include_evidence: bool = False,
) -> dict[str, Any]:
    """Indexed single-term lookup from authoritative SQLite tables (A01.5)."""
    tkey = norm_term_key(term)
    if not tkey:
        return {'ok': False, 'error': 'empty term'}

    trow = conn.execute(
        'SELECT term, bucket, category, visibility, status FROM glossary_terms WHERE term_key=?',
        (tkey,),
    ).fetchone()
    if trow is None:
        return {'ok': True, 'found': False, 'term': term}

    vrows = conn.execute(
        'SELECT context_key, translation, status FROM glossary_variants WHERE term_key=?',
        (tkey,),
    ).fetchall()
    occ_row = conn.execute(
        'SELECT COUNT(DISTINCT idx) FROM glossary_evidence WHERE term_key=?',
        (tkey,),
    ).fetchone()
    conflict_row = conn.execute(
        'SELECT COUNT(*) FROM glossary_conflicts WHERE term_key=? AND open=1 AND blocking=1',
        (tkey,),
    ).fetchone()

    result: dict[str, Any] = {
        'ok': True,
        'found': True,
        'term': str(trow[0]),
        'bucket': str(trow[1]),
        'classification': str(trow[2]),
        'visibility': str(trow[3]),
        'status': str(trow[4]),
        'occurrences': int(occ_row[0] or 0) if occ_row else 0,
        'blocking': bool(conflict_row and int(conflict_row[0] or 0) > 0),
        'variants': [
            {'context_key': str(ck), 'translation': str(tr), 'status': str(st)}
            for ck, tr, st in vrows
        ],
    }
    if include_evidence:
        erows = conn.execute(
            'SELECT idx, edid, form_id, context_key, translation, source, chunk, status '
            'FROM glossary_evidence WHERE term_key=? ORDER BY idx LIMIT 100',
            (tkey,),
        ).fetchall()
        result['evidence'] = [
            {
                'idx': int(idx),
                'edid': str(edid),
                'form_id': str(fid),
                'context_key': str(ck),
                'translation': str(tr),
                'source': str(src),
                'chunk': str(chk),
                'status': str(st),
            }
            for idx, edid, fid, ck, tr, src, chk, st in erows
        ]
    return result


def export_open_conflicts_only(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return strictly unresolved blocking conflicts for clean glossary_conflicts.json (A01.6)."""
    rows = conn.execute(
        'SELECT c.issue_id, t.term, c.context_key, c.classification, c.term_key '
        'FROM glossary_conflicts c '
        'JOIN glossary_terms t ON t.term_key = c.term_key '
        'WHERE c.open=1 AND c.blocking=1 '
        'ORDER BY c.context_key, t.term'
    ).fetchall()
    out: list[dict[str, Any]] = []
    for iid, term, ckey, cls, tkey in rows:
        vrows = conn.execute(
            'SELECT DISTINCT translation FROM glossary_variants WHERE term_key=? AND context_key=?',
            (tkey, ckey),
        ).fetchall()
        variants = []
        for (tr,) in vrows:
            erows = conn.execute(
                'SELECT idx, edid, source, chunk FROM glossary_evidence '
                'WHERE term_key=? AND context_key=? AND translation=? ORDER BY idx',
                (tkey, ckey, tr),
            ).fetchall()
            variants.append({
                'ru': str(tr),
                'records': [
                    {'idx': int(i), 'edid': str(e), 'source': str(s), 'source_file': str(chk)}
                    for i, e, s, chk in erows
                ],
            })
        out.append({
            'issue_id': str(iid),
            'term': str(term),
            'kind': str(cls),
            'open': True,
            'blocking': True,
            'context_key': str(ckey),
            'variants': variants,
        })
    return out


def sync_approved_from_sqlite(
    conn: sqlite3.Connection,
    work_dir: Path,
    *,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Sync approved glossary decisions against authoritative SQLite records & evidence (A01.12).

    Zero dependency on derived files (glossary_conflicts.json, glossary.json, GLOSSARY.md).
    Updates SQLite FIRST inside BEGIN IMMEDIATE checking rowcount, then publishes out/ent_*.json.
    """
    import hashlib
    work_dir = Path(work_dir)
    rows = conn.execute(
        '''
        SELECT d.issue_id, d.term_key, d.context_key, d.translation,
               e.idx, r.translation, r.output_rel, COALESCE(t.term, d.term_key)
        FROM glossary_decisions d
        JOIN glossary_evidence e ON e.term_key = d.term_key AND e.context_key = d.context_key
        JOIN records r ON r.idx = e.idx
        LEFT JOIN glossary_terms t ON t.term_key = d.term_key
        WHERE d.action = 'approve'
          AND TRIM(d.translation) != ''
          AND r.output_rel LIKE 'out/ent_%'
          AND r.translation != d.translation
        GROUP BY e.idx
        ORDER BY e.idx
        '''
    ).fetchall()

    changes = [
        {
            'issue_id': str(iid),
            'file': str(out_rel),
            'idx': str(idx),
            'term': str(term),
            'old': str(cur_tr),
            'new': str(target_tr).strip(),
        }
        for iid, _tk, _ck, target_tr, idx, cur_tr, out_rel, term in rows
        if str(target_tr).strip()
    ]

    if dry_run or not changes:
        return {
            'ok': True,
            'source': 'sqlite',
            'dry_run': dry_run,
            'planned': len(changes),
            'updated': 0,
            'sample_changes': changes[:15],
        }

    now = datetime.now(timezone.utc).isoformat()
    batch_id = 'gsync_sq_' + hashlib.sha256(
        '|'.join(f"{ch['idx']}:{ch['new']}" for ch in changes).encode('utf-8')
    ).hexdigest()[:10]
    applied: list[dict[str, Any]] = []
    skipped_stale: list[dict[str, Any]] = []
    conn.execute('BEGIN IMMEDIATE')
    try:
        for ch in changes:
            idx_i = int(ch['idx'])
            cur_rec = conn.execute(
                'UPDATE records SET translation=?, updated_at=? WHERE idx=? AND translation=?',
                (ch['new'], now, idx_i, ch['old']),
            )
            if cur_rec.rowcount != 1:
                skipped_stale.append({'idx': idx_i, 'term': ch['term'], 'reason': 'sqlite_value_changed'})
                continue
            cur_live = conn.execute('SELECT status FROM glossary_live WHERE idx=?', (idx_i,)).fetchone()
            old_st = str(cur_live[0]) if cur_live else 'provisional'
            conn.execute(
                "UPDATE glossary_live SET translation=?, status='approved', revision=revision+1 WHERE idx=? AND translation=?",
                (ch['new'], idx_i, ch['old']),
            )
            conn.execute(
                'INSERT INTO glossary_change_log (batch_id, issue_id, idx, old_value, new_value, old_status, new_status, rule, actor, created_at) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (batch_id, ch['issue_id'], idx_i, ch['old'], ch['new'], old_st, 'approved', 'glossary_sync_sqlite', 'glossary_sync', now),
            )
            applied.append(ch)
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    # Publish applied changes to out/ent_*.json when present (recoverable from SQLite even if deleted)
    touched: dict[Path, list[dict[str, Any]]] = {}
    for ch in applied:
        fp = work_dir / Path(ch['file'])
        if fp.is_file():
            touched.setdefault(fp, []).append(ch)
    for fp, items in touched.items():
        fresh = json.loads(fp.read_text(encoding='utf-8'))
        for ch in items:
            fresh[str(ch['idx'])] = ch['new']
        tmp = fp.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(fresh, ensure_ascii=False, indent=2), encoding='utf-8')
        tmp.replace(fp)

    return {
        'ok': len(skipped_stale) == 0,
        'source': 'sqlite',
        'dry_run': False,
        'batch_id': batch_id,
        'planned': len(changes),
        'updated': len(applied),
        'skipped_stale': skipped_stale,
        'sample_changes': applied[:15],
    }
