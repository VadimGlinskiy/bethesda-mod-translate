"""Conflict classification, BDD policy, batch review, glossary sync, and series patterns (G02.5, G02.7-G02.10, G02.12)."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from translator.glossary_state import (
    apply_decision,
    load_or_initialize_glossary_state,
    save_glossary_state,
)


def classify_conflict(conflict: dict[str, Any]) -> tuple[str, bool]:
    """Classify a glossary conflict into (category, blocks_completion) (G02.5, G02.7, G02.20).

    Per G02.20, different GRUPs alone never mask an internal conflict within the same GRUP.
    """
    variants = [v for v in conflict.get('variants', []) if isinstance(v, dict)]
    sources: set[str] = set()
    grups: set[str] = set()
    sexes: set[str] = set()
    by_grup: dict[str, set[str]] = {}
    by_grup_sex: dict[tuple[str, str], set[str]] = {}
    for v in variants:
        ru = str(v.get('ru') or '').strip()
        for r in v.get('records', []):
            if not isinstance(r, dict):
                continue
            if r.get('source'):
                sources.add(str(r['source']).strip().lower())
            g = str(r.get('grup') or '').strip().upper()
            sx = str(r.get('sex') or '').strip().upper()
            if g:
                grups.add(g)
                if ru:
                    by_grup.setdefault(g, set()).add(ru)
            if sx:
                sexes.add(sx)
            if g or sx:
                if ru:
                    by_grup_sex.setdefault((g, sx), set()).add(ru)

    if 'manual' in sources or 'manual_review' in sources:
        if len(variants) >= 2:
            return 'manual_conflict', True
    if sources == {'bdd'}:
        return 'bdd_ambiguity', False
    # Check if ANY single (grup, sex) bucket still has >= 2 competing translations
    has_internal_conflict = any(len(trs) >= 2 for trs in by_grup_sex.values())
    if has_internal_conflict:
        return 'translation_conflict', True
    if len(sexes) >= 2 and grups <= {'NPC_'}:
        return 'gender_variant', False
    if conflict.get('kind') == 'context_conflict' and len(grups) >= 2 and all(len(trs) == 1 for trs in by_grup.values()):
        return 'context_variant', False
    if conflict.get('kind') == 'translation_conflict':
        return 'translation_conflict', True
    return 'unclassified', True


def summarize_glossary_issues(work_dir: Path) -> dict[str, Any]:
    """Return blocking vs informational breakdown for open glossary conflicts (G02.20)."""
    work_dir = Path(work_dir)
    conflicts_path = work_dir / 'glossary_conflicts.json'
    if not conflicts_path.is_file():
        return {
            'blocking_count': 0,
            'info_count': 0,
            'open_total': 0,
            'breakdown': {},
            'blocking_issues': [],
        }
    conflicts = json.loads(conflicts_path.read_text(encoding='utf-8'))
    breakdown: dict[str, int] = {}
    blocking_issues: list[dict[str, Any]] = []
    info_count = 0
    open_total = 0
    for c in conflicts:
        if not isinstance(c, dict) or c.get('open') is not True:
            continue
        open_total += 1
        cat, is_blocking = classify_conflict(c)
        breakdown[cat] = breakdown.get(cat, 0) + 1
        if is_blocking:
            blocking_issues.append(c)
        else:
            info_count += 1
    return {
        'blocking_count': len(blocking_issues),
        'info_count': info_count,
        'open_total': open_total,
        'breakdown': breakdown,
        'blocking_issues': blocking_issues,
    }


def _conflict_fingerprint(c: dict[str, Any]) -> str:
    """Deterministic fingerprint of a conflict's content for stale-batch detection (G04.9)."""
    ctx = c.get('context') or {}
    payload = {
        'issue_id': str(c.get('issue_id') or ''),
        'term': str(c.get('term') or ''),
        'open': bool(c.get('open')),
        'context': {
            'grup': str(ctx.get('grup') or ''),
            'champ': str(ctx.get('champ') or ''),
            'sex': str(ctx.get('sex') or ''),
            'scope': str(ctx.get('scope') or ''),
        },
        'variants': sorted(
            (
                str(v.get('ru') or ''),
                sorted(int(r['idx']) for r in v.get('records', []) if isinstance(r, dict) and str(r.get('idx', '')).isdecimal()),
            )
            for v in c.get('variants', [])
            if isinstance(v, dict)
        ),
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()[:16]


def _load_manifest_ids(work_dir: Path) -> tuple[str, str]:
    mp = work_dir / 'state' / 'manifest.json'
    if not mp.is_file():
        return '', ''
    try:
        data = json.loads(mp.read_text(encoding='utf-8'))
        if isinstance(data, dict):
            return str(data.get('project_id') or ''), str(data.get('source_xml_sha256') or '')
    except (OSError, ValueError):
        pass
    return '', ''


def build_review_batch(
    work_dir: Path,
    *,
    limit: int = 30,
    grup_filter: str | None = None,
    include_info: bool = False,
    group_series: bool = False,
) -> dict[str, Any]:
    """Return a compact batch of open glossary conflicts bound to a deterministic batch_id (G02.9, G04.9).

    By default returns blocking conflicts only (pass include_info=True to include context/bdd/gender info items).
    """
    work_dir = Path(work_dir)
    conflicts_path = work_dir / 'glossary_conflicts.json'
    if not conflicts_path.is_file():
        return {'ok': False, 'error': f'missing {conflicts_path}'}

    conflicts = json.loads(conflicts_path.read_text(encoding='utf-8'))
    open_cs = [c for c in conflicts if isinstance(c, dict) and c.get('open') is True]
    if not include_info:
        open_cs = [c for c in open_cs if classify_conflict(c)[1]]
    if grup_filter:
        gf = grup_filter.strip().upper()
        open_cs = [c for c in open_cs if str((c.get('context') or {}).get('grup') or '').upper() == gf]

    # Group by (category, grup, term) for coherent batching
    open_cs.sort(key=lambda c: (
        classify_conflict(c)[0],
        str((c.get('context') or {}).get('grup') or ''),
        str(c.get('term') or '').casefold(),
    ))
    selected = open_cs[:max(1, int(limit))]
    if not selected:
        return {'ok': True, 'state': 'complete', 'remaining_open': 0, 'issues': {}}

    project_id, source_xml_sha256 = _load_manifest_ids(work_dir)
    issue_fingerprints = {
        str(c.get('issue_id') or ''): _conflict_fingerprint(c)
        for c in selected
    }
    issue_ids = [str(c.get('issue_id') or '') for c in selected]
    batch_seed = '|'.join([project_id, source_xml_sha256, *issue_ids, *(issue_fingerprints[i] for i in issue_ids)])
    batch_id = 'gr_' + hashlib.sha256(batch_seed.encode('utf-8')).hexdigest()[:10]
    issues_out: dict[str, dict[str, Any]] = {}
    issue_map: dict[str, str] = {}
    for pos, c in enumerate(selected, 1):
        sk = str(pos)
        issue_map[sk] = str(c.get('issue_id') or '')
        vs_map: dict[str, str] = {}
        counts_map: dict[str, int] = {}
        for vi, v in enumerate(c.get('variants', [])):
            vk = chr(ord('a') + vi)
            vs_map[vk] = str(v.get('ru') or '')
            counts_map[vk] = len(v.get('records', []))
        ctx = c.get('context') or {}
        cat, blocking = classify_conflict(c)
        issue_entry: dict[str, Any] = {
            'issue_id': c.get('issue_id'),
            'term': c.get('term'),
            'category': cat,
            'blocking': blocking,
            'context': f"{ctx.get('grup', '*')}.{ctx.get('champ', '*')}",
            'variants': vs_map,
            'counts': counts_map,
        }
        # G04.16: classify near-duplicates using stdlib helper for compact review grouping
        if len(vs_map) >= 2:
            from translator.glossary_history import classify_near_duplicate
            vals = list(vs_map.values())
            dup_kind, dup_ratio = classify_near_duplicate(vals[0], vals[1])
            issue_entry['dup_hint'] = dup_kind
            issue_entry['dup_ratio'] = dup_ratio
        issues_out[sk] = issue_entry

    batch_state = {
        'batch_id': batch_id,
        'project_id': project_id,
        'source_xml_sha256': source_xml_sha256,
        'issue_fingerprints': issue_fingerprints,
        'issue_map': issue_map,
        'variants_map': {k: v['variants'] for k, v in issues_out.items()},
    }
    batches_dir = work_dir / 'state' / 'glossary_batches'
    batches_dir.mkdir(parents=True, exist_ok=True)
    (batches_dir / f'{batch_id}.json').write_text(
        json.dumps(batch_state, ensure_ascii=False, separators=(',', ':')),
        encoding='utf-8',
    )
    out_batch: dict[str, Any] = {
        'ok': True,
        'state': 'ready',
        'batch_id': batch_id,
        'count': len(issues_out),
        'remaining_open': len(open_cs),
        'issues': issues_out,
    }
    if group_series:
        out_batch['series_groups'] = {
            'omod_caliber': detect_omod_caliber_series(open_cs),
            'part_series': group_series_conflicts(open_cs, prefix='Part'),
        }
    return out_batch


def submit_review_batch(
    work_dir: Path,
    response: dict[str, Any],
    *,
    author: str = 'agent_batch',
) -> dict[str, Any]:
    """Apply a batch of agent glossary decisions bound to batch_id (G02.9)."""
    work_dir = Path(work_dir)
    batch_id = str(response.get('batch_id') or '').strip()
    if not batch_id:
        return {'ok': False, 'error': 'missing batch_id'}
    batch_file = work_dir / 'state' / 'glossary_batches' / f'{batch_id}.json'
    if not batch_file.is_file():
        return {'ok': False, 'error': f'unknown batch_id: {batch_id}'}

    batch_state = json.loads(batch_file.read_text(encoding='utf-8'))
    cur_project_id, cur_source_sha = _load_manifest_ids(work_dir)
    if batch_state.get('project_id') and cur_project_id and batch_state['project_id'] != cur_project_id:
        return {'ok': False, 'error': 'batch_project_mismatch', 'batch_id': batch_id}
    if batch_state.get('source_xml_sha256') and cur_source_sha and batch_state['source_xml_sha256'] != cur_source_sha:
        return {'ok': False, 'error': 'batch_source_xml_mismatch', 'batch_id': batch_id}
    issue_fingerprints = batch_state.get('issue_fingerprints') or {}
    issue_map = batch_state['issue_map']
    variants_map = batch_state['variants_map']
    conflicts_path = work_dir / 'glossary_conflicts.json'
    conflicts_by_id = {
        str(c.get('issue_id')): c
        for c in json.loads(conflicts_path.read_text(encoding='utf-8'))
        if isinstance(c, dict)
    }

    glossary_path = work_dir / 'glossary.json'
    markdown_path = work_dir / 'GLOSSARY.md'
    existing_glossary = json.loads(glossary_path.read_text(encoding='utf-8')) if glossary_path.is_file() else {}
    existing_markdown = markdown_path.read_text(encoding='utf-8') if markdown_path.is_file() else None
    state = load_or_initialize_glossary_state(work_dir, existing_glossary, existing_markdown)

    applied = 0
    errors: list[str] = []
    decisions = response.get('decisions') or {}
    for sk, dec in decisions.items():
        if sk not in issue_map or not isinstance(dec, dict):
            errors.append(f'unknown key: {sk}')
            continue
        iid = issue_map[sk]
        c = conflicts_by_id.get(iid)
        if c is None:
            errors.append(f'conflict not found: {iid}')
            continue
        expected_fp = issue_fingerprints.get(iid)
        if expected_fp and _conflict_fingerprint(c) != expected_fp:
            errors.append(f'stale_conflict:{iid}')
            continue
        action = str(dec.get('action') or 'approve')
        if action == 'correct':
            translation = str(dec.get('translation') or '').strip()
            eff_action = 'approve'
        elif action == 'approve':
            vk = str(dec.get('variant') or '')
            translation = variants_map.get(sk, {}).get(vk) or str(dec.get('translation') or '').strip()
            eff_action = 'approve'
        elif action in ('reject', 'defer'):
            translation = None
            eff_action = action
        else:
            errors.append(f'unsupported action for {sk}: {action}')
            continue
        ctx = c.get('context') or {}
        state = apply_decision(
            state,
            issue_id=iid,
            term=str(c.get('term') or ''),
            grup=str(ctx.get('grup') or ''),
            champ=str(ctx.get('champ') or ''),
            sex=str(ctx.get('sex') or ''),
            scope=str(ctx.get('scope') or ''),
            action=eff_action,
            translation=translation,
            author=author,
            reason=str(dec.get('reason') or ''),
        )
        applied += 1

    if applied:
        save_glossary_state(work_dir, state)
    # G03.3: handle optional declarative series_decisions in batch review submission
    series_applied = 0
    series_decisions = response.get('series_decisions') or []
    if isinstance(series_decisions, list) and series_decisions:
        import sqlite3
        from datetime import datetime, timezone
        from translator.glossary_history import apply_declarative_pattern
        now_s = datetime.now(timezone.utc).isoformat()
        db_path = work_dir / 'state' / 'project.sqlite'
        conn = sqlite3.connect(str(db_path), timeout=30.0) if db_path.is_file() else None
        saved_patterns: list[dict[str, Any]] = []
        try:
            for sd in series_decisions:
                if not isinstance(sd, dict):
                    errors.append('invalid series_decision entry')
                    continue
                pid = str(sd.get('pattern_id') or '').strip()
                src_tpl = str(sd.get('source_template') or '').strip()
                tgt_tpl = str(sd.get('target_template') or '').strip()
                sample_src = str(sd.get('sample_source') or '').strip()
                if not pid or not src_tpl or not tgt_tpl:
                    errors.append(f'incomplete series_decision: {pid or "<missing>"}')
                    continue
                if sample_src and apply_declarative_pattern(sample_src, src_tpl, tgt_tpl) is None:
                    errors.append(f'invalid pattern template for sample: {pid}')
                    continue
                rec_pat = {
                    'pattern_id': pid,
                    'game': str(sd.get('game') or ''),
                    'grup': str(sd.get('grup') or '*').upper(),
                    'champ': str(sd.get('champ') or '*').upper(),
                    'source_template': src_tpl,
                    'target_template': tgt_tpl,
                    'status': 'approved',
                    'scope': str(sd.get('scope') or 'project'),
                    'version': int(sd.get('version') or 1),
                    'updated_at': now_s,
                }
                if conn is not None:
                    conn.execute(
                        'INSERT INTO glossary_patterns '
                        '(pattern_id, game, grup, champ, source_template, target_template, status, scope, version, updated_at) '
                        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) '
                        'ON CONFLICT(pattern_id) DO UPDATE SET '
                        'source_template=excluded.source_template, target_template=excluded.target_template, '
                        'status=excluded.status, version=glossary_patterns.version+1, updated_at=excluded.updated_at',
                        (
                            rec_pat['pattern_id'], rec_pat['game'], rec_pat['grup'], rec_pat['champ'],
                            rec_pat['source_template'], rec_pat['target_template'], rec_pat['status'],
                            rec_pat['scope'], rec_pat['version'], rec_pat['updated_at'],
                        ),
                    )
                saved_patterns.append(rec_pat)
                series_applied += 1
            if conn is not None and series_applied:
                conn.commit()
        finally:
            if conn is not None:
                conn.close()
        if saved_patterns:
            pat_path = work_dir / 'state' / 'glossary_patterns.json'
            pat_path.parent.mkdir(parents=True, exist_ok=True)
            existing_pats: list[dict[str, Any]] = []
            if pat_path.is_file():
                try:
                    loaded = json.loads(pat_path.read_text(encoding='utf-8'))
                    if isinstance(loaded, list):
                        existing_pats = loaded
                except (OSError, ValueError):
                    pass
            by_pid = {str(p.get('pattern_id')): p for p in existing_pats if isinstance(p, dict)}
            for p in saved_patterns:
                by_pid[p['pattern_id']] = p
            tmp_p = pat_path.with_suffix('.json.tmp')
            tmp_p.write_text(json.dumps(list(by_pid.values()), ensure_ascii=False, indent=2), encoding='utf-8')
            tmp_p.replace(pat_path)
    out_sr: dict[str, Any] = {'ok': len(errors) == 0, 'batch_id': batch_id, 'applied': applied, 'errors': errors}
    if series_decisions:
        out_sr['series_applied'] = series_applied
    return out_sr


def sync_approved_decisions(
    work_dir: Path,
    *,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Find (and optionally update) entity rows that diverge from approved glossary decisions (G02.10, A01.12).

    Prefers authoritative SQLite tables (glossary_decisions + glossary_evidence + records) so deleting
    derived exports (glossary_conflicts.json / glossary.json / GLOSSARY.md) never affects sync.
    """
    work_dir = Path(work_dir)
    # A01.12: SQLite-first path (zero dependency on derived JSON/Markdown exports)
    db_path = work_dir / 'state' / 'project.sqlite'
    has_sqlite_decisions = False
    if db_path.is_file():
        import sqlite3
        from translator.migrations.runner import CURRENT_SCHEMA_VERSION, get_schema_version
        from translator.glossary_store import sync_approved_from_sqlite
        _conn = sqlite3.connect(str(db_path), timeout=30.0)
        try:
            if get_schema_version(_conn) >= CURRENT_SCHEMA_VERSION:
                _ev_cnt = int(_conn.execute('SELECT COUNT(*) FROM glossary_evidence').fetchone()[0] or 0)
                if _ev_cnt > 0:
                    return sync_approved_from_sqlite(_conn, work_dir, dry_run=dry_run)
                _dec_cnt = int(_conn.execute('SELECT COUNT(*) FROM glossary_decisions').fetchone()[0] or 0)
                has_sqlite_decisions = _dec_cnt > 0
        finally:
            _conn.close()

    conflicts_path = work_dir / 'glossary_conflicts.json'
    out_dir = work_dir / 'out'
    state_path = work_dir / 'state' / 'glossary_decisions.json'
    if not conflicts_path.is_file():
        has_file_decisions = False
        if state_path.is_file():
            try:
                _gd = json.loads(state_path.read_text(encoding='utf-8'))
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                return {'ok': False, 'error': 'missing glossary_conflicts.json and unreadable state/glossary_decisions.json'}
            if isinstance(_gd, dict):
                _raw_d = _gd.get('decisions')
                has_file_decisions = bool(_raw_d)
            else:
                return {'ok': False, 'error': 'missing glossary_conflicts.json and invalid state/glossary_decisions.json'}
        if has_file_decisions or has_sqlite_decisions:
            return {'ok': False, 'error': 'missing glossary_conflicts.json while glossary decisions are present'}
        return {
            'ok': True,
            'dry_run': dry_run,
            'planned': 0,
            'updated': 0,
            'applied': 0,
            'changes': [],
            'sample_changes': [],
        }

    if not out_dir.is_dir():
        return {'ok': False, 'error': 'missing out/'}

    conflicts = json.loads(conflicts_path.read_text(encoding='utf-8'))
    if not state_path.is_file():
        return {'ok': True, 'dry_run': dry_run, 'planned': 0, 'updated': 0, 'changes': []}

    gstate = json.loads(state_path.read_text(encoding='utf-8'))
    raw_decisions = gstate.get('decisions', {})
    # G04.1: support canonical dict {issue_id: decision} as well as legacy list
    approved_by_issue: dict[str, str] = {}
    if isinstance(raw_decisions, dict):
        for iid, d in raw_decisions.items():
            if isinstance(d, dict) and d.get('action') == 'approve' and str(d.get('translation') or '').strip():
                approved_by_issue[str(iid)] = str(d['translation']).strip()
    elif isinstance(raw_decisions, list):
        for d in raw_decisions:
            if isinstance(d, dict) and d.get('action') == 'approve' and str(d.get('translation') or '').strip():
                approved_by_issue[str(d.get('issue_id'))] = str(d['translation']).strip()
    else:
        return {'ok': False, 'error': f'unexpected decisions schema: {type(raw_decisions).__name__}'}

    changes: list[dict[str, Any]] = []
    file_cache: dict[Path, dict[str, str]] = {}

    for c in conflicts:
        iid = str(c.get('issue_id') or '')
        target_ru = approved_by_issue.get(iid)
        if not target_ru:
            continue
        for v in c.get('variants', []):
            cur_ru = str(v.get('ru') or '')
            if cur_ru == target_ru:
                continue
            for rec in v.get('records', []):
                sf = str(rec.get('source_file') or '')
                if not sf.startswith('out/ent_'):
                    continue  # strictly standalone entity chunks only (never dialogue/books/quests)
                fp = work_dir / Path(sf)
                if not fp.is_file():
                    continue
                if fp not in file_cache:
                    file_cache[fp] = json.loads(fp.read_text(encoding='utf-8'))
                idx_s = str(rec.get('idx'))
                if idx_s in file_cache[fp] and file_cache[fp][idx_s] == cur_ru:
                    changes.append({
                        'issue_id': iid,
                        'file': sf,
                        'idx': idx_s,
                        'term': c.get('term'),
                        'old': cur_ru,
                        'new': target_ru,
                    })
                    if not dry_run:
                        file_cache[fp][idx_s] = target_ru

    updated = 0
    if not dry_run and changes:
        # G02.24 / G04.2: update SQLite records + glossary_live + glossary_change_log FIRST inside BEGIN IMMEDIATE,
        # checking rowcount so stale JSON never overwrites newer SQLite values.
        import sqlite3
        from datetime import datetime, timezone
        db_path = work_dir / 'state' / 'project.sqlite'
        now = datetime.now(timezone.utc).isoformat()
        batch_id = 'gsync_' + hashlib.sha256(
            '|'.join(f"{ch['idx']}:{ch['new']}" for ch in changes).encode('utf-8')
        ).hexdigest()[:10]
        applied_changes: list[dict[str, Any]] = []
        skipped_stale: list[dict[str, Any]] = []
        if not db_path.is_file():
            return {'ok': False, 'error': f'missing SQLite state: {db_path}', 'planned': len(changes), 'updated': 0}
        conn = sqlite3.connect(str(db_path), timeout=30.0)
        try:
            conn.execute('BEGIN IMMEDIATE')
            for ch in changes:
                idx_i = int(ch['idx'])
                cur_rec = conn.execute(
                    'UPDATE records SET translation=?, updated_at=? WHERE idx=? AND translation=?',
                    (ch['new'], now, idx_i, ch['old']),
                )
                if cur_rec.rowcount != 1:
                    skipped_stale.append({'idx': idx_i, 'term': ch.get('term'), 'reason': 'sqlite_value_changed'})
                    continue
                cur_live = conn.execute(
                    'SELECT status FROM glossary_live WHERE idx=?',
                    (idx_i,),
                ).fetchone()
                old_live_status = str(cur_live[0]) if cur_live else 'provisional'
                conn.execute(
                    "UPDATE glossary_live SET translation=?, status='approved', revision=revision+1 WHERE idx=? AND translation=?",
                    (ch['new'], idx_i, ch['old']),
                )
                conn.execute(
                    'INSERT INTO glossary_change_log (batch_id, issue_id, idx, old_value, new_value, old_status, new_status, rule, actor, created_at) '
                    'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                    (batch_id, str(ch.get('issue_id') or ''), idx_i, ch['old'], ch['new'], old_live_status, 'approved', 'glossary_sync', 'glossary_sync', now),
                )
                applied_changes.append(ch)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        if applied_changes:
            # Reload and write only applied_changes to out/*.json
            touched_files: dict[Path, list[dict[str, Any]]] = {}
            for ch in applied_changes:
                touched_files.setdefault(work_dir / Path(ch['file']), []).append(ch)
            for fp, items in touched_files.items():
                fresh = json.loads(fp.read_text(encoding='utf-8'))
                for ch in items:
                    fresh[str(ch['idx'])] = ch['new']
                tmp = fp.with_suffix('.json.tmp')
                tmp.write_text(json.dumps(fresh, ensure_ascii=False, indent=2), encoding='utf-8')
                tmp.replace(fp)
        updated = len(applied_changes)
        return {
            'ok': len(skipped_stale) == 0,
            'dry_run': False,
            'batch_id': batch_id,
            'planned': len(changes),
            'updated': updated,
            'skipped_stale': skipped_stale,
            'sample_changes': applied_changes[:15],
        }

    return {
        'ok': True,
        'dry_run': dry_run,
        'planned': len(changes),
        'updated': updated,
        'sample_changes': changes[:15],
    }


def detect_series_patterns(terms: list[str], *, min_count: int = 3) -> list[dict[str, Any]]:
    """Detect repeated '<Prefix> <Component>' or '<Component> <Suffix>' patterns (G02.12)."""
    prefix_counts: Counter[str] = Counter()
    suffix_counts: Counter[str] = Counter()
    examples_p: dict[str, list[str]] = {}
    examples_s: dict[str, list[str]] = {}
    for raw in terms:
        toks = (raw or '').strip().split()
        if len(toks) < 2:
            continue
        p, s = toks[0], toks[-1]
        prefix_counts[p] += 1
        suffix_counts[s] += 1
        if len(examples_p.setdefault(p, [])) < 3:
            examples_p[p].append(raw.strip())
        if len(examples_s.setdefault(s, [])) < 3:
            examples_s[s].append(raw.strip())
    out: list[dict[str, Any]] = []
    for p, cnt in prefix_counts.most_common(20):
        if cnt >= min_count:
            out.append({'pattern': f'{p} {{component}}', 'count': cnt, 'examples': examples_p[p]})
    for s, cnt in suffix_counts.most_common(20):
        if cnt >= min_count:
            out.append({'pattern': f'{{component}} {s}', 'count': cnt, 'examples': examples_s[s]})
    return out


_CALIBER_RECEIVER_RE = re.compile(r'^(\.?\d+(?:\.\d+)?(?:mm)?)\s+([A-Za-z]+)$')


def apply_glossary_corrections(
    conn,
    corrections: dict[str, dict[str, Any]],
    *,
    batch_id: str,
    created_at: str,
    source_xml_sha256: str = '',
    actor: str = 'agent',
) -> dict[str, Any]:
    """Apply explicit glossary_corrections only on provisional rows matching previous value & revision (G02.17, G03.2)."""
    from translator.glossary_auto_resolve import _MARKERS_RE, _NUMBERS_RE
    from translator.glossary_live import log_glossary_change
    applied: list[int] = []
    queued_for_review: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for k, corr in (corrections or {}).items():
        if not str(k).isdecimal() or not isinstance(corr, dict):
            skipped.append({'key': k, 'reason': 'invalid_entry'})
            continue
        idx = int(k)
        prev = str(corr.get('previous') or '').strip()
        prop = str(corr.get('proposed') or '').strip()
        reason = str(corr.get('reason') or '').strip()
        if not prop or prev == prop:
            skipped.append({'idx': idx, 'reason': 'empty_or_unchanged'})
            continue
        # G03.2: expected_revision is mandatory
        exp_rev = corr.get('expected_revision')
        if exp_rev is None:
            skipped.append({'idx': idx, 'reason': 'missing_expected_revision'})
            continue
        # G03.2: reject corrections that alter numbers or markers
        if (
            tuple(m.lower() for m in _NUMBERS_RE.findall(prev)) != tuple(m.lower() for m in _NUMBERS_RE.findall(prop))
            or tuple(_MARKERS_RE.findall(prev)) != tuple(_MARKERS_RE.findall(prop))
        ):
            queued_for_review.append({'idx': idx, 'reason': 'numbers_or_markers_mismatch', 'proposed': prop})
            continue
        row = conn.execute(
            'SELECT translation, status, revision FROM glossary_live WHERE idx=?',
            (idx,),
        ).fetchone()
        if row is None:
            skipped.append({'idx': idx, 'reason': 'not_in_glossary_live'})
            continue
        cur_tr, cur_st, cur_rev = str(row[0]), str(row[1]), int(row[2])
        if int(exp_rev) != cur_rev:
            queued_for_review.append({'idx': idx, 'reason': 'revision_mismatch', 'proposed': prop})
            continue
        if cur_st != 'provisional' or cur_tr.strip() != prev:
            queued_for_review.append({'idx': idx, 'reason': f'protected_status:{cur_st}', 'proposed': prop})
            continue
        conn.execute(
            'UPDATE glossary_live SET translation=?, revision=? WHERE idx=?',
            (prop, cur_rev + 1, idx),
        )
        # G03.2: keep records table consistent with glossary_live inside the same transaction
        conn.execute(
            'UPDATE records SET translation=?, updated_at=? WHERE idx=? AND translation=?',
            (prop, created_at, idx, cur_tr),
        )
        log_glossary_change(
            conn,
            batch_id=batch_id,
            idx=idx,
            old_value=cur_tr,
            new_value=prop,
            old_status=cur_st,
            new_status=cur_st,
            rule=f'glossary_correction:{reason}' if reason else 'glossary_correction',
            source_xml_sha256=source_xml_sha256,
            actor=actor,
            created_at=created_at,
        )
        applied.append(idx)
    return {'applied': applied, 'queued_for_review': queued_for_review, 'skipped': skipped}


def detect_omod_caliber_series(conflicts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group OMOD conflicts matching '<caliber> <Part>' templates (G02.21)."""
    buckets: dict[str, list[dict[str, Any]]] = {}
    for c in conflicts:
        if not isinstance(c, dict) or c.get('open') is not True:
            continue
        ctx = c.get('context') or {}
        if str(ctx.get('grup') or '').upper() != 'OMOD':
            continue
        m = _CALIBER_RECEIVER_RE.match(str(c.get('term') or '').strip())
        if not m:
            continue
        caliber, part = m.group(1), m.group(2)
        tpl = f'{{caliber}} {part}'
        buckets.setdefault(tpl, []).append({
            'issue_id': c.get('issue_id'),
            'term': c.get('term'),
            'caliber': caliber,
            'variants': [v.get('ru') for v in c.get('variants', [])],
        })
    return [
        {'template': tpl, 'count': len(items), 'items': items}
        for tpl, items in sorted(buckets.items(), key=lambda x: -len(x[1]))
    ]


def group_series_conflicts(conflicts: list[dict[str, Any]], *, prefix: str = 'Part') -> list[dict[str, Any]]:
    """Group open conflicts sharing a leading series word like 'Part <component>' (G02.22)."""
    pfx = prefix.strip().lower() + ' '
    groups: list[dict[str, Any]] = []
    for c in conflicts:
        if not isinstance(c, dict) or c.get('open') is not True:
            continue
        term = str(c.get('term') or '').strip()
        if not term.lower().startswith(pfx):
            continue
        groups.append({
            'issue_id': c.get('issue_id'),
            'term': term,
            'component': term[len(pfx):].strip(),
            'context': f"{(c.get('context') or {}).get('grup', '*')}.{(c.get('context') or {}).get('champ', '*')}",
            'variants': [v.get('ru') for v in c.get('variants', [])],
        })
    return groups
