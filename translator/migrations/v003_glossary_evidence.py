"""Migration v003: machine traceability table glossary_evidence (A01.5)."""
from __future__ import annotations

import sqlite3


def upgrade(conn: sqlite3.Connection) -> None:
    conn.execute(
        '''
        CREATE TABLE IF NOT EXISTS glossary_evidence (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            term_key    TEXT NOT NULL,
            context_key TEXT NOT NULL,
            idx         INTEGER NOT NULL,
            edid        TEXT NOT NULL DEFAULT '',
            form_id     TEXT NOT NULL DEFAULT '',
            translation TEXT NOT NULL,
            source      TEXT NOT NULL DEFAULT 'entity_output',
            chunk       TEXT NOT NULL DEFAULT '',
            status      TEXT NOT NULL DEFAULT 'provisional',
            created_at  TEXT NOT NULL,
            UNIQUE (term_key, context_key, idx, source)
        )
        '''
    )
    conn.execute(
        'CREATE INDEX IF NOT EXISTS idx_glossary_evidence_term ON glossary_evidence (term_key, context_key)'
    )
    conn.execute(
        'CREATE INDEX IF NOT EXISTS idx_glossary_evidence_idx ON glossary_evidence (idx)'
    )
