"""Domain models, data-layer separation, translation revisions, and dependency graph (A03.1-A03.4).

100% Python stdlib (dataclasses / enum / typing / sqlite3). Zero external dependencies.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class DataLayer(str, Enum):
    FACT = 'fact'               # immutable within a source revision (ORIGINAL, EDID, FormID, sex)
    TRANSLATION = 'translation' # versioned accepted strings
    EVIDENCE = 'evidence'       # preserved provenance rows (BDD, model, manual)
    DECISION = 'decision'       # audited approve/reject/defer decisions
    DERIVED = 'derived'         # recomputable indexes, scores, conflict lists
    VIEW = 'view'               # recoverable Markdown/JSON reports


LAYER_POLICIES: dict[DataLayer, str] = {
    DataLayer.FACT: 'immutable',
    DataLayer.TRANSLATION: 'versioned',
    DataLayer.EVIDENCE: 'preserved',
    DataLayer.DECISION: 'audited',
    DataLayer.DERIVED: 'recomputable',
    DataLayer.VIEW: 'recoverable',
}

_DEP_STRENGTHS = frozenset({'hint_passed', 'used', 'confirmed_impact'})


@dataclass(frozen=True)
class Project:
    project_id: str
    mod_id: str
    root_path: str
    schema_version: int = 4
    layout_version: int = 1


@dataclass(frozen=True)
class SourceRevision:
    source_id: str
    mod_id: str
    sha256: str
    total_records: int
    encoding: str = 'utf-8'


@dataclass(frozen=True)
class SourceRecord:
    idx: int
    grup: str
    champ: str
    form_id: str
    edid: str
    original: str
    sex: str = ''
    index: str = ''


@dataclass(frozen=True)
class Translation:
    idx: int
    text: str
    revision: int = 1
    source_kind: str = 'translation_output'
    status: str = 'validated'


@dataclass(frozen=True)
class TranslationDecision:
    issue_id: str
    term_key: str
    context_key: str
    action: str
    translation: str = ''
    author: str = ''
    reason: str = ''


@dataclass(frozen=True)
class GlossaryTerm:
    term_key: str
    term: str
    bucket: str = 'glossary'
    category: str = 'canonical'
    visibility: str = 'reference'
    status: str = 'provisional'


@dataclass(frozen=True)
class GlossaryVariant:
    term_key: str
    context_key: str
    translation: str
    status: str = 'provisional'
    source_best: str = 'entity_output'


@dataclass(frozen=True)
class GlossaryEvidence:
    term_key: str
    context_key: str
    idx: int
    translation: str
    source: str
    edid: str = ''
    form_id: str = ''
    chunk: str = ''


@dataclass(frozen=True)
class GlossaryConflict:
    issue_id: str
    term_key: str
    context_key: str
    classification: str
    blocking: bool = True
    open: bool = True


@dataclass(frozen=True)
class TranslationTask:
    task_id: str
    dispatch_id: str
    kind: str
    chunk: str
    worker_id: str = 'default'
    status: str = 'open'


@dataclass(frozen=True)
class ReviewTask:
    batch_id: str
    issue_ids: tuple[str, ...] = ()
    status: str = 'open'


@dataclass(frozen=True)
class ValidationResult:
    ok: bool
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class PublishedArtifact:
    rel_path: str
    sha256: str
    layer: DataLayer = DataLayer.VIEW
    meta: dict[str, Any] = field(default_factory=dict)


def init_domain_tables(conn: sqlite3.Connection) -> None:
    """Create translation_revisions (A03.3) and translation_dependencies (A03.4) tables."""
    conn.execute(
        '''
        CREATE TABLE IF NOT EXISTS translation_revisions (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            idx             INTEGER NOT NULL,
            prev_revision   INTEGER NOT NULL DEFAULT 0,
            new_translation TEXT NOT NULL,
            source_kind     TEXT NOT NULL DEFAULT '',
            reason          TEXT NOT NULL DEFAULT '',
            task_id         TEXT NOT NULL DEFAULT '',
            source_sha256   TEXT NOT NULL DEFAULT '',
            decision_id     TEXT NOT NULL DEFAULT '',
            author          TEXT NOT NULL DEFAULT '',
            created_at      TEXT NOT NULL
        )
        '''
    )
    conn.execute(
        'CREATE INDEX IF NOT EXISTS idx_translation_rev_idx ON translation_revisions (idx, id)'
    )
    conn.execute(
        '''
        CREATE TABLE IF NOT EXISTS translation_dependencies (
            term_key    TEXT NOT NULL,
            target_idx  INTEGER NOT NULL,
            target_kind TEXT NOT NULL DEFAULT 'entity',
            strength    TEXT NOT NULL DEFAULT 'hint_passed',
            updated_at  TEXT NOT NULL,
            PRIMARY KEY (term_key, target_idx)
        )
        '''
    )
    conn.execute(
        'CREATE INDEX IF NOT EXISTS idx_translation_dep_term ON translation_dependencies (term_key, strength)'
    )


def record_translation_revision(
    conn: sqlite3.Connection,
    *,
    idx: int,
    new_translation: str,
    source_kind: str = '',
    reason: str = '',
    task_id: str = '',
    source_sha256: str = '',
    decision_id: str = '',
    author: str = '',
    created_at: str = '',
) -> int:
    """Append a versioned revision row for a single record translation (A03.3)."""
    init_domain_tables(conn)
    row = conn.execute(
        'SELECT COALESCE(MAX(prev_revision), -1) + 1 FROM translation_revisions WHERE idx=?',
        (int(idx),),
    ).fetchone()
    prev_rev = int(row[0] or 0) if row else 0
    now = created_at or datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        'INSERT INTO translation_revisions '
        '(idx, prev_revision, new_translation, source_kind, reason, task_id, source_sha256, decision_id, author, created_at) '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        (int(idx), prev_rev, new_translation, source_kind, reason, task_id, source_sha256, decision_id, author, now),
    )
    return int(cur.lastrowid or 0)


def get_translation_history(conn: sqlite3.Connection, idx: int) -> list[dict[str, Any]]:
    """Return chronological revision history for a record index (A03.3)."""
    init_domain_tables(conn)
    rows = conn.execute(
        'SELECT id, prev_revision, new_translation, source_kind, reason, task_id, source_sha256, decision_id, author, created_at '
        'FROM translation_revisions WHERE idx=? ORDER BY id ASC',
        (int(idx),),
    ).fetchall()
    return [
        {
            'id': int(r[0]),
            'prev_revision': int(r[1]),
            'new_translation': str(r[2]),
            'source_kind': str(r[3]),
            'reason': str(r[4]),
            'task_id': str(r[5]),
            'source_sha256': str(r[6]),
            'decision_id': str(r[7]),
            'author': str(r[8]),
            'created_at': str(r[9]),
        }
        for r in rows
    ]


def record_term_dependency(
    conn: sqlite3.Connection,
    term_key: str,
    target_idx: int,
    *,
    target_kind: str = 'entity',
    strength: str = 'hint_passed',
    updated_at: str = '',
) -> None:
    """Record a term-to-record dependency distinguishing hint/use/impact (A03.4)."""
    if strength not in _DEP_STRENGTHS:
        raise ValueError(f'invalid dependency strength: {strength!r}')
    init_domain_tables(conn)
    now = updated_at or datetime.now(timezone.utc).isoformat()
    conn.execute(
        'INSERT INTO translation_dependencies (term_key, target_idx, target_kind, strength, updated_at) '
        'VALUES (?, ?, ?, ?, ?) '
        'ON CONFLICT(term_key, target_idx) DO UPDATE SET '
        'target_kind=excluded.target_kind, strength=excluded.strength, updated_at=excluded.updated_at',
        (term_key.strip().casefold(), int(target_idx), target_kind, strength, now),
    )


def find_impacted_records(
    conn: sqlite3.Connection,
    term_key: str,
    *,
    min_strength: str | None = None,
) -> list[dict[str, Any]]:
    """Return records potentially impacted by a change to term_key (A03.4)."""
    init_domain_tables(conn)
    tk = term_key.strip().casefold()
    if min_strength:
        rows = conn.execute(
            'SELECT target_idx, target_kind, strength FROM translation_dependencies '
            'WHERE term_key=? AND strength=? ORDER BY target_idx',
            (tk, min_strength),
        ).fetchall()
    else:
        rows = conn.execute(
            'SELECT target_idx, target_kind, strength FROM translation_dependencies '
            'WHERE term_key=? ORDER BY target_idx',
            (tk,),
        ).fetchall()
    return [
        {'idx': int(i), 'target_kind': str(k), 'strength': str(s)}
        for i, k, s in rows
    ]
