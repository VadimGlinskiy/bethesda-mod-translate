"""Migration v001: baseline schema_migrations marker (A01.1)."""
from __future__ import annotations

import sqlite3


def upgrade(conn: sqlite3.Connection) -> None:
    conn.execute(
        '''
        CREATE TABLE IF NOT EXISTS schema_meta (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        '''
    )
    conn.execute(
        "INSERT OR IGNORE INTO schema_meta (key, value) VALUES ('storage_model', 'sqlite_single_source')"
    )
