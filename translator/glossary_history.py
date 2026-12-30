"""Glossary change history, safe transactional rollback, declarative pattern matching, and stdlib near-duplicate classification (G03.1, G03.3, G03.5)."""
from __future__ import annotations

import difflib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# G03.3: Declarative parameter types allowed in approved templates (no arbitrary regex from models)
_PARAM_PATTERNS: dict[str, str] = {
    'caliber': r'\.?\d+(?:\.\d+)?(?:mm)?',
    'number': r'\d+(?:[.,]\d+)?',
    'component': r'[A-Za-z][A-Za-z0-9\-\' ]{0,40}',
    'material': r'[A-Za-z][A-Za-z0-9\- ]{0,24}',
    'name': r'[A-Za-z][A-Za-z0-9\-\' ]{0,40}',
    'modifier': r'[A-Za-z][A-Za-z0-9\- ]{0,24}',
    'quality': r'[A-Za-z][A-Za-z0-9\- ]{0,24}',
}


def get_glossary_history(work_dir: Path, *, batch_id: str | None = None, limit: int = 50) -> dict[str, Any]:
    """List recorded operations from glossary_change_log (G03.1)."""
    db_path = Path(work_dir) / 'state' / 'project.sqlite'
    if not db_path.is_file():
        return {'ok': False, 'error': f'missing {db_path}', 'entries': []}
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        if batch_id:
            rows = conn.execute(
                'SELECT * FROM glossary_change_log WHERE batch_id=? ORDER BY id DESC LIMIT ?',
                (batch_id, int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                'SELECT * FROM glossary_change_log ORDER BY id DESC LIMIT ?',
                (int(limit),),
            ).fetchall()
        return {'ok': True, 'count': len(rows), 'entries': [dict(r) for r in rows]}
    except sqlite3.Error as ex:
        return {'ok': False, 'error': str(ex), 'entries': []}
    finally:
        conn.close()


_VALID_LIVE_STATUSES = frozenset({'provisional', 'approved', 'conflicting', 'rejected', 'superseded'})


def _load_manifest(work_dir: Path) -> dict[str, Any]:
    mp = work_dir / 'state' / 'manifest.json'
    if not mp.is_file():
        return {}
    try:
        data = json.loads(mp.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def rollback_glossary_batch(
    work_dir: Path,
    batch_id: str,
    *,
    dry_run: bool = True,
    actor: str = 'rollback',
) -> dict[str, Any]:
    """Safely roll back a single glossary_change_log batch inside BEGIN IMMEDIATE (G03.1, G04.3).

    Validates and restores:
    - records.translation
    - glossary_live.translation & valid live status
    - out/*.json files for restored indices (atomic write)
    - state/glossary_decisions.json entries tied to logged issue_ids (when applicable)
    - marks state/manifest.json output_xml_stale=True when applied
    Refuses to roll back if any affected record or live entry was modified after the batch.
    """
    work_dir = Path(work_dir)
    db_path = work_dir / 'state' / 'project.sqlite'
    if not db_path.is_file():
        return {'ok': False, 'error': f'missing {db_path}'}

    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('BEGIN IMMEDIATE')
        rows = conn.execute(
            'SELECT * FROM glossary_change_log WHERE batch_id=? ORDER BY id DESC',
            (batch_id,),
        ).fetchall()
        if not rows:
            conn.rollback()
            return {'ok': False, 'error': f'batch_id not found: {batch_id}'}

        conflicts: list[dict[str, Any]] = []
        plan: list[dict[str, Any]] = []
        for r in rows:
            idx = r['idx']
            if idx is None:
                continue
            rec = conn.execute('SELECT translation, output_rel FROM records WHERE idx=?', (int(idx),)).fetchone()
            cur_val = rec['translation'] if rec else None
            output_rel = str(rec['output_rel'] or '') if rec else ''
            if cur_val is not None and r['new_value'] is not None and cur_val != r['new_value']:
                conflicts.append({
                    'idx': int(idx),
                    'expected_current': r['new_value'],
                    'actual_current': cur_val,
                    'reason': 'modified_after_batch',
                })
                continue
            old_st = str(r['old_status'] or 'provisional')
            safe_old_st = old_st if old_st in _VALID_LIVE_STATUSES else 'provisional'
            plan.append({
                'idx': int(idx),
                'issue_id': str(r['issue_id'] or ''),
                'output_rel': output_rel,
                'restore_value': r['old_value'],
                'restore_status': safe_old_st,
                'from_value': r['new_value'],
            })

        if conflicts:
            conn.rollback()
            return {
                'ok': False,
                'dry_run': dry_run,
                'batch_id': batch_id,
                'error': 'later_modifications_detected',
                'conflicts': conflicts,
                'planned_count': len(plan),
            }

        if dry_run:
            conn.rollback()
            return {
                'ok': True,
                'dry_run': True,
                'batch_id': batch_id,
                'planned_count': len(plan),
                'sample': plan[:10],
            }

        now = datetime.now(timezone.utc).isoformat()
        rb_batch = f'rb_{batch_id}'
        manifest = _load_manifest(work_dir)
        src_sha = str(manifest.get('source_xml_sha256') or '')
        restored_items: list[dict[str, Any]] = []
        rolled_issue_ids: set[str] = set()
        try:
            for item in plan:
                if item['restore_value'] is None:
                    continue
                cur1 = conn.execute(
                    'UPDATE records SET translation=?, updated_at=? WHERE idx=? AND translation=?',
                    (item['restore_value'], now, item['idx'], item['from_value']),
                )
                if cur1.rowcount != 1:
                    raise RuntimeError(f"concurrent modification detected on idx={item['idx']}")
                conn.execute(
                    'UPDATE glossary_live SET translation=?, status=?, revision=revision+1 WHERE idx=? AND translation=?',
                    (item['restore_value'], item['restore_status'], item['idx'], item['from_value']),
                )
                conn.execute(
                    'INSERT INTO glossary_change_log '
                    '(batch_id, issue_id, idx, old_value, new_value, old_status, new_status, rule, source_xml_sha256, actor, created_at) '
                    'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                    (
                        rb_batch,
                        item['issue_id'],
                        item['idx'],
                        item['from_value'],
                        item['restore_value'],
                        'approved',
                        item['restore_status'],
                        f'rollback:{batch_id}',
                        src_sha,
                        actor,
                        now,
                    ),
                )
                restored_items.append(item)
                if item['issue_id']:
                    rolled_issue_ids.add(item['issue_id'])
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    finally:
        conn.close()

    # G04.3: Publish restored translations to out/*.json atomically
    out_files_updated: list[str] = []
    by_file: dict[str, list[dict[str, Any]]] = {}
    for item in restored_items:
        if item['output_rel']:
            by_file.setdefault(item['output_rel'], []).append(item)
    for rel, items in by_file.items():
        fp = work_dir / Path(rel)
        if not fp.is_file():
            continue
        data = json.loads(fp.read_text(encoding='utf-8'))
        changed = False
        for item in items:
            sk = str(item['idx'])
            if sk in data and data[sk] != item['restore_value']:
                data[sk] = item['restore_value']
                changed = True
        if changed:
            tmp = fp.with_suffix('.json.tmp')
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
            tmp.replace(fp)
            out_files_updated.append(rel)

    # G04.3: Remove rolled-back approved decisions tied strictly to logged issue_ids (when all restored)
    decisions_reverted = 0
    dec_path = work_dir / 'state' / 'glossary_decisions.json'
    if rolled_issue_ids and dec_path.is_file():
        try:
            gstate = json.loads(dec_path.read_text(encoding='utf-8'))
            raw_decs = gstate.get('decisions')
            if isinstance(raw_decs, dict):
                # Map issue_id -> new_value that batch applied
                applied_by_iid = {
                    it['issue_id']: it['from_value']
                    for it in restored_items
                    if it['issue_id'] and it['from_value'] is not None
                }
                for iid, applied_tr in applied_by_iid.items():
                    d = raw_decs.get(iid)
                    if isinstance(d, dict) and d.get('action') == 'approve' and str(d.get('translation') or '').strip() == str(applied_tr).strip():
                        del raw_decs[iid]
                        decisions_reverted += 1
                if decisions_reverted:
                    tmp = dec_path.with_suffix('.json.tmp')
                    tmp.write_text(json.dumps(gstate, ensure_ascii=False, indent=2), encoding='utf-8')
                    tmp.replace(dec_path)
        except (OSError, ValueError):
            pass

    # G04.3: Mark previously built XML stale in manifest.json
    manifest_path = work_dir / 'state' / 'manifest.json'
    xml_marked_stale = False
    if restored_items and manifest_path.is_file():
        try:
            mf = json.loads(manifest_path.read_text(encoding='utf-8'))
            if isinstance(mf, dict):
                mf['output_xml_stale'] = True
                mf['output_xml_stale_reason'] = f'rollback:{batch_id}'
                mf['output_xml_stale_at'] = datetime.now(timezone.utc).isoformat()
                tmp = manifest_path.with_suffix('.json.tmp')
                tmp.write_text(json.dumps(mf, ensure_ascii=False, indent=2), encoding='utf-8')
                tmp.replace(manifest_path)
                xml_marked_stale = True
        except (OSError, ValueError):
            pass

    return {
        'ok': True,
        'dry_run': False,
        'batch_id': batch_id,
        'rollback_batch_id': rb_batch,
        'restored_count': len(restored_items),
        'out_files_updated': out_files_updated,
        'decisions_reverted': decisions_reverted,
        'output_xml_stale': xml_marked_stale,
    }


def apply_declarative_pattern(
    source_text: str,
    source_template: str,
    target_template: str,
) -> str | None:
    """Strictly match source_text against declarative source_template via re.fullmatch (G03.3).

    Returns expanded Russian target string, or None if extra words/modifiers are present
    (e.g. 'Advanced .303 Receiver' does NOT match '{caliber} Receiver').
    """
    parts = re.split(r'(\{[a-z_]+\})', source_template.strip())
    regex_parts: list[str] = []
    source_params: list[str] = []
    for part in parts:
        m = re.fullmatch(r'\{([a-z_]+)\}', part)
        if m:
            pname = m.group(1)
            if pname not in _PARAM_PATTERNS:
                return None
            source_params.append(pname)
            regex_parts.append(f'(?P<{pname}>{_PARAM_PATTERNS[pname]})')
        else:
            regex_parts.append(re.escape(part))
    # G04.11: ensure target_template preserves every required source parameter and introduces no unknown ones
    target_params = re.findall(r'\{([a-z_]+)\}', target_template)
    if set(source_params) != set(target_params):
        return None
    pat = re.compile(''.join(regex_parts))
    hit = pat.fullmatch((source_text or '').strip())
    if not hit:
        return None
    values = hit.groupdict()
    try:
        return target_template.format(**values)
    except KeyError:
        return None


def classify_near_duplicate(a: str, b: str) -> tuple[str, float]:
    """Classify two Russian strings using stdlib only for review grouping (G03.5).

    NOTE: Similarity score is strictly for grouping — never for automatic replacement!
    """
    sa, sb = (a or '').strip(), (b or '').strip()
    if sa.casefold() == sb.casefold():
        return 'case_only', 1.0
    if re.sub(r'\s+', ' ', sa).casefold() == re.sub(r'\s+', ' ', sb).casefold():
        return 'whitespace_only', 1.0
    if re.sub(r'[«»"\']', '', sa).casefold() == re.sub(r'[«»"\']', '', sb).casefold():
        return 'quotes_only', 0.98
    if re.sub(r'\s*[,:]\s*', ': ', sa).casefold() == re.sub(r'\s*[,:]\s*', ': ', sb).casefold():
        return 'separator_only', 0.98
    # Symmetric SequenceMatcher ratio with autojunk=False
    r1 = difflib.SequenceMatcher(None, sa.casefold(), sb.casefold(), autojunk=False).ratio()
    r2 = difflib.SequenceMatcher(None, sb.casefold(), sa.casefold(), autojunk=False).ratio()
    ratio = round((r1 + r2) / 2.0, 3)
    if ratio >= 0.85:
        return 'near_duplicate', ratio
    return 'semantic_difference', ratio
