"""Migration v004: authoritative glossary_decisions & history tables (A01.1, A01.2)."""
from __future__ import annotations

import sqlite3


def upgrade(conn: sqlite3.Connection) -> None:
    conn.execute(
        '''
        CREATE TABLE IF NOT EXISTS glossary_decisions (
            issue_id    TEXT PRIMARY KEY,
            term_key    TEXT NOT NULL,
            context_key TEXT NOT NULL,
            action      TEXT NOT NULL,
            translation TEXT NOT NULL DEFAULT '',
            author      TEXT NOT NULL DEFAULT '',
            reason      TEXT NOT NULL DEFAULT '',
            updated_at  TEXT NOT NULL
        )
        '''
    )
    conn.execute(
        '''
        CREATE TABLE IF NOT EXISTS glossary_decision_history (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            issue_id    TEXT NOT NULL,
            action      TEXT NOT NULL,
            translation TEXT NOT NULL DEFAULT '',
            author      TEXT NOT NULL DEFAULT '',
            reason      TEXT NOT NULL DEFAULT '',
            created_at  TEXT NOT NULL
        )
        '''
    )
    conn.execute(
        'CREATE INDEX IF NOT EXISTS idx_glossary_decision_hist_issue ON glossary_decision_history (issue_id)'
    )
