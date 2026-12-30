"""Live SQLite glossary, entity grouping priority, term leases, and term frequency index (G02.1-G02.4, G02.11, G02.13, G02.19, G02.25).

IMPORTANT (G02.13): Schema tables are created strictly inside ProjectState.init_schema().
Functions in this module MUST NOT call executescript(), commit(), or open new connections,
so they remain 100% atomic inside caller BEGIN IMMEDIATE transactions.
"""
from __future__ import annotations

import re
import sqlite3
from collections import Counter
from typing import Any

# Generic modifiers that must NOT be leased exclusively by parallel workers (G02.4)
_GENERIC_MODIFIERS = frozenset({
    'standard', 'heavy', 'light', 'short', 'long', 'improved', 'advanced',
    'automatic', 'basic', 'refined', 'reinforced', 'calibrated', 'hardened',
    'sharp', 'blunt', 'small', 'large', 'medium', 'worn', 'new', 'old',
})

# Fallout 4 default GRUP priority order for entity batching (G02.3)
ENTITY_GRUP_PRIORITY: dict[str, int] = {
    'FACT': 1, 'NPC_': 1, 'CLAS': 1,
    'LCTN': 2, 'CELL': 2, 'WRLD': 2,
    'WEAP': 3, 'ARMO': 3, 'AMMO': 3,
    'OMOD': 4,
    'HDPT': 5,
    'QUST': 6,
}

LIVE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS glossary_live (
    term_key    TEXT NOT NULL,
    context_key TEXT NOT NULL,
    idx         INTEGER NOT NULL,
    translation TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'entity_output',
    chunk       TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'provisional',
    revision    INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (term_key, context_key, idx)
);
CREATE INDEX IF NOT EXISTS idx_glossary_live_lookup
    ON glossary_live (term_key, context_key, status);

CREATE TABLE IF NOT EXISTS glossary_term_leases (
    term_key    TEXT NOT NULL,
    context_key TEXT NOT NULL,
    worker_id   TEXT NOT NULL,
    task_id     TEXT NOT NULL DEFAULT '',
    dispatch_id TEXT NOT NULL DEFAULT '',
    lease_until REAL NOT NULL,
    PRIMARY KEY (term_key, context_key)
);

CREATE TABLE IF NOT EXISTS glossary_change_log (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id          TEXT NOT NULL,
    issue_id          TEXT NOT NULL DEFAULT '',
    idx               INTEGER,
    old_value         TEXT,
    new_value         TEXT,
    old_status        TEXT,
    new_status        TEXT,
    rule              TEXT NOT NULL DEFAULT '',
    rule_version      TEXT NOT NULL DEFAULT '1',
    source_xml_sha256 TEXT NOT NULL DEFAULT '',
    actor             TEXT NOT NULL DEFAULT '',
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_glossary_change_log_batch
    ON glossary_change_log (batch_id);

CREATE TABLE IF NOT EXISTS glossary_migrations (
    migration_id TEXT PRIMARY KEY,
    applied_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS glossary_patterns (
    pattern_id      TEXT PRIMARY KEY,
    game            TEXT NOT NULL DEFAULT '',
    grup            TEXT NOT NULL DEFAULT '*',
    champ           TEXT NOT NULL DEFAULT '*',
    source_template TEXT NOT NULL,
    target_template TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'approved',
    scope           TEXT NOT NULL DEFAULT 'project',
    version         INTEGER NOT NULL DEFAULT 1,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dialogue_context_index (
    idx        INTEGER PRIMARY KEY,
    scene_key  TEXT NOT NULL DEFAULT '',
    speaker    TEXT NOT NULL DEFAULT '',
    quest      TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_dialogue_context_scene
    ON dialogue_context_index (scene_key);
"""


def norm_term_key(text: str) -> str:
    return re.sub(r'\s+', ' ', (text or '').strip()).casefold()


def make_context_key(grup: str, champ: str, sex: str = '') -> str:
    g = (grup or '').strip().upper()
    c = (champ or '').strip().upper()
    s = (sex or '').strip().upper()
    return f'{g}.{c}:{s}' if s else f'{g}.{c}'


def record_live_terms(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> int:
    """Upsert accepted entity translations idempotently into glossary_live (G02.1, G02.13).

    Caller owns the transaction and schema initialization.
    """
    saved = 0
    for row in rows:
        tkey = norm_term_key(str(row.get('term') or ''))
        trans = str(row.get('translation') or '').strip()
        if not tkey or not trans:
            continue
        ckey = make_context_key(
            str(row.get('grup') or ''),
            str(row.get('champ') or ''),
            str(row.get('sex') or ''),
        )
        idx = int(row['idx'])
        source = str(row.get('source') or 'entity_output')
        chunk = str(row.get('chunk') or '')
        status = str(row.get('status') or 'provisional')
        cur = conn.execute(
            'SELECT translation, status, revision FROM glossary_live WHERE term_key=? AND context_key=? AND idx=?',
            (tkey, ckey, idx),
        ).fetchone()
        if cur is not None:
            old_trans, old_status, old_rev = cur
            if old_trans == trans and old_status == status:
                continue  # idempotent: do not bump revision on repeat submit
            if old_status == 'approved' and status == 'provisional':
                continue  # never downgrade an approved entry
            conn.execute(
                'UPDATE glossary_live SET translation=?, source=?, chunk=?, status=?, revision=? '
                'WHERE term_key=? AND context_key=? AND idx=?',
                (trans, source, chunk, status, int(old_rev) + 1, tkey, ckey, idx),
            )
        else:
            conn.execute(
                'INSERT INTO glossary_live (term_key, context_key, idx, translation, source, chunk, status, revision) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, 1)',
                (tkey, ckey, idx, trans, source, chunk, status),
            )
        saved += 1
    return saved


def get_live_hints(
    conn: sqlite3.Connection,
    term_keys: list[str],
    context_key: str,
) -> dict[str, dict[str, str]]:
    """Return unambiguous approved/provisional hints for matching (term_key, context_key) (G02.2, G02.15)."""
    norm_keys = sorted({norm_term_key(k) for k in term_keys if norm_term_key(k)})
    if not norm_keys:
        return {}
    placeholders = ','.join('?' for _ in norm_keys)
    rows = conn.execute(
        f'SELECT term_key, translation, status FROM glossary_live '
        f"WHERE context_key=? AND status IN ('approved', 'provisional') AND term_key IN ({placeholders})",
        (context_key, *norm_keys),
    ).fetchall()
    by_term: dict[str, list[tuple[str, str]]] = {}
    for tk, tr, st in rows:
        by_term.setdefault(str(tk), []).append((str(tr), str(st)))
    out: dict[str, dict[str, str]] = {}
    for tk, entries in by_term.items():
        approved = {tr for tr, st in entries if st == 'approved'}
        if len(approved) == 1:
            out[tk] = {'translation': next(iter(approved)), 'strength': 'required'}
            continue
        if len(approved) > 1:
            continue  # conflicting approved values: never force one
        prov = {tr for tr, _ in entries}
        if len(prov) == 1:
            out[tk] = {'translation': next(iter(prov)), 'strength': 'recommended'}
    return out


def entity_priority_key(esp, grup_priority: dict[str, int] | None = None) -> tuple[int, str, str, str]:
    """Deterministic ordering key grouping related entities together (G02.3, G02.18)."""
    prio_map = grup_priority if grup_priority is not None else ENTITY_GRUP_PRIORITY
    grup = (esp.findtext('GRUP') or '').strip().upper()
    champ = (esp.findtext('CHAMP') or '').strip().upper()
    edid = (esp.findtext('EDID') or '').strip()
    orig = norm_term_key(esp.findtext('ORIGINAL') or '')
    edid_series = '_'.join(edid.split('_')[:3]) if '_' in edid else edid[:12]
    return (prio_map.get(grup, 99), f'{grup}.{champ}', edid_series.casefold(), orig)


def reserve_terms(
    conn: sqlite3.Connection,
    worker_id: str,
    lease_until: float,
    now_ts: float,
    items: list[tuple[str, str]],
    *,
    task_id: str = '',
    dispatch_id: str = '',
) -> tuple[bool, list[tuple[str, str]]]:
    """Atomically reserve non-generic (term_key, context_key) pairs bound to task/dispatch (G02.4, G02.19)."""
    conn.execute('DELETE FROM glossary_term_leases WHERE lease_until <= ?', (now_ts,))
    filtered = [
        (norm_term_key(t), c) for t, c in items
        if norm_term_key(t) and norm_term_key(t) not in _GENERIC_MODIFIERS
    ]
    conflicts: list[tuple[str, str]] = []
    for tkey, ckey in filtered:
        row = conn.execute(
            'SELECT worker_id, dispatch_id FROM glossary_term_leases WHERE term_key=? AND context_key=?',
            (tkey, ckey),
        ).fetchone()
        if row is not None and (row[0] != worker_id or (dispatch_id and row[1] and row[1] != dispatch_id)):
            conflicts.append((tkey, ckey))
    if conflicts:
        return False, conflicts
    for tkey, ckey in filtered:
        conn.execute(
            'INSERT INTO glossary_term_leases (term_key, context_key, worker_id, task_id, dispatch_id, lease_until) '
            'VALUES (?, ?, ?, ?, ?, ?) '
            'ON CONFLICT(term_key, context_key) DO UPDATE SET '
            'worker_id=excluded.worker_id, task_id=excluded.task_id, '
            'dispatch_id=excluded.dispatch_id, lease_until=excluded.lease_until',
            (tkey, ckey, worker_id, task_id, dispatch_id, lease_until),
        )
    return True, []


def release_dispatch_terms(conn: sqlite3.Connection, *, task_id: str = '', dispatch_id: str = '', worker_id: str = '') -> int:
    """Release leases for a specific dispatch (preferred) or task_id (G02.19)."""
    if dispatch_id:
        cur = conn.execute('DELETE FROM glossary_term_leases WHERE dispatch_id=?', (dispatch_id,))
    elif task_id:
        cur = conn.execute('DELETE FROM glossary_term_leases WHERE task_id=?', (task_id,))
    elif worker_id:
        cur = conn.execute('DELETE FROM glossary_term_leases WHERE worker_id=?', (worker_id,))
    else:
        return 0
    return int(cur.rowcount or 0)


def release_worker_terms(conn: sqlite3.Connection, worker_id: str) -> int:
    return release_dispatch_terms(conn, worker_id=worker_id)


def log_glossary_change(
    conn: sqlite3.Connection,
    *,
    batch_id: str,
    created_at: str,
    issue_id: str = '',
    idx: int | None = None,
    old_value: str | None = None,
    new_value: str | None = None,
    old_status: str | None = None,
    new_status: str | None = None,
    rule: str = '',
    rule_version: str = '1',
    source_xml_sha256: str = '',
    actor: str = '',
) -> None:
    conn.execute(
        'INSERT INTO glossary_change_log '
        '(batch_id, issue_id, idx, old_value, new_value, old_status, new_status, rule, rule_version, source_xml_sha256, actor, created_at) '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        (batch_id, issue_id, idx, old_value, new_value, old_status, new_status, rule, rule_version, source_xml_sha256, actor, created_at),
    )


def analyze_term_frequencies(esps: list) -> dict[str, int]:
    """Return normalized ORIGINAL frequency map for entity prioritization (G02.11)."""
    counter: Counter[str] = Counter()
    for e in esps:
        tkey = norm_term_key(e.findtext('ORIGINAL') or '')
        if tkey:
            counter[tkey] += 1
    return dict(counter)


def migrate_legacy_to_live(
    conn: sqlite3.Connection,
    work_dir: Any,
    esps: list,
    *,
    created_at: str = '',
) -> dict[str, Any]:
    """Idempotently backfill glossary_live from validated records and approved decisions (G02.13b).

    Rejected, retry, review, and disputed records are never promoted to mandatory hints.
    Caller owns the transaction and schema initialization.
    """
    import json
    from datetime import datetime, timezone
    from pathlib import Path

    mig_id = 'legacy_live_backfill_v1'
    row = conn.execute('SELECT 1 FROM glossary_migrations WHERE migration_id=?', (mig_id,)).fetchone()
    if row is not None:
        return {'skipped': True, 'migration_id': mig_id, 'backfilled': 0, 'promoted_approved': 0}

    now = created_at or datetime.now(timezone.utc).isoformat()
    rec_rows = conn.execute(
        "SELECT idx, chunk, translation FROM records WHERE status='validated' AND translation IS NOT NULL AND TRIM(translation) != ''"
    ).fetchall()
    live_rows: list[dict[str, Any]] = []
    for idx, chunk, trans in rec_rows:
        i = int(idx)
        if not (0 <= i < len(esps)):
            continue
        e = esps[i]
        orig = (e.findtext('ORIGINAL') or '').strip()
        if not orig:
            continue
        comm = e.findtext('COMMENTAIRE') or ''
        sex = 'М' if 'Sex : Мужчина' in comm else ('Ж' if 'Sex : Женщина' in comm else '')
        live_rows.append({
            'idx': i,
            'term': orig,
            'grup': e.findtext('GRUP') or '',
            'champ': e.findtext('CHAMP') or '',
            'sex': sex,
            'translation': str(trans).strip(),
            'chunk': str(chunk or ''),
            'source': 'legacy_backfill',
            'status': 'provisional',
        })
    backfilled = record_live_terms(conn, live_rows) if live_rows else 0

    promoted = 0
    dec_path = Path(work_dir) / 'state' / 'glossary_decisions.json'
    if dec_path.is_file():
        try:
            gstate = json.loads(dec_path.read_text(encoding='utf-8'))
            raw_decs = gstate.get('decisions') if isinstance(gstate, dict) else None
            if isinstance(raw_decs, dict):
                for d in raw_decs.values():
                    if not isinstance(d, dict) or d.get('action') != 'approve':
                        continue
                    tr = str(d.get('translation') or '').strip()
                    tkey = norm_term_key(str(d.get('term') or ''))
                    if not tr or not tkey:
                        continue
                    ctx = d.get('context') if isinstance(d.get('context'), dict) else {}
                    ckey = make_context_key(
                        str(ctx.get('grup') or d.get('grup') or ''),
                        str(ctx.get('champ') or d.get('champ') or ''),
                        str(ctx.get('sex') or d.get('sex') or ''),
                    )
                    cur = conn.execute(
                        "UPDATE glossary_live SET status='approved', revision=revision+1 "
                        "WHERE term_key=? AND context_key=? AND translation=? AND status='provisional'",
                        (tkey, ckey, tr),
                    )
                    promoted += int(cur.rowcount or 0)
        except (OSError, ValueError):
            pass

    conn.execute('INSERT INTO glossary_migrations (migration_id, applied_at) VALUES (?, ?)', (mig_id, now))
    return {'skipped': False, 'migration_id': mig_id, 'backfilled': backfilled, 'promoted_approved': promoted}


def upsert_dialogue_context_index(conn: sqlite3.Connection, rows: list[dict[str, Any]], *, updated_at: str = '') -> int:
    """Persist dialogue scene/speaker/quest context index into SQLite (G04.17)."""
    from datetime import datetime, timezone
    now = updated_at or datetime.now(timezone.utc).isoformat()
    saved = 0
    for r in rows:
        conn.execute(
            'INSERT INTO dialogue_context_index (idx, scene_key, speaker, quest, updated_at) '
            'VALUES (?, ?, ?, ?, ?) '
            'ON CONFLICT(idx) DO UPDATE SET '
            'scene_key=excluded.scene_key, speaker=excluded.speaker, quest=excluded.quest, updated_at=excluded.updated_at',
            (
                int(r['idx']),
                str(r.get('scene_key') or ''),
                str(r.get('speaker') or ''),
                str(r.get('quest') or ''),
                now,
            ),
        )
        saved += 1
    return saved


def get_dialogue_context_index(conn: sqlite3.Connection, indices: list[int]) -> dict[int, dict[str, str]]:
    """Fetch persisted dialogue context rows for requested indices without rescanning files (G04.17)."""
    if not indices:
        return {}
    uniq = sorted({int(i) for i in indices})
    placeholders = ','.join('?' for _ in uniq)
    rows = conn.execute(
        f'SELECT idx, scene_key, speaker, quest FROM dialogue_context_index WHERE idx IN ({placeholders})',
        uniq,
    ).fetchall()
    return {
        int(i): {'scene_key': str(sk), 'speaker': str(sp), 'quest': str(qu)}
        for i, sk, sp, qu in rows
    }
