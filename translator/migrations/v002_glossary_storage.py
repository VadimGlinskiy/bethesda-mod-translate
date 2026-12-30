"""Migration v002: authoritative SQLite glossary & translation_memory tables (A01.2, A01.3)."""
from __future__ import annotations

import sqlite3


def upgrade(conn: sqlite3.Connection) -> None:
    conn.execute(
        '''
        CREATE TABLE IF NOT EXISTS glossary_terms (
            term_key    TEXT PRIMARY KEY,
            term        TEXT NOT NULL,
            bucket      TEXT NOT NULL DEFAULT 'glossary',
            category    TEXT NOT NULL DEFAULT 'canonical',
            visibility  TEXT NOT NULL DEFAULT 'reference',
            status      TEXT NOT NULL DEFAULT 'provisional',
            updated_at  TEXT NOT NULL
        )
        '''
    )
    conn.execute(
        '''
        CREATE TABLE IF NOT EXISTS glossary_contexts (
            context_key TEXT PRIMARY KEY,
            grup        TEXT NOT NULL DEFAULT '',
            champ       TEXT NOT NULL DEFAULT '',
            sex         TEXT NOT NULL DEFAULT '',
            scope       TEXT NOT NULL DEFAULT '',
            label_ru    TEXT NOT NULL DEFAULT ''
        )
        '''
    )
    conn.execute(
        '''
        CREATE TABLE IF NOT EXISTS glossary_variants (
            term_key    TEXT NOT NULL,
            context_key TEXT NOT NULL,
            translation TEXT NOT NULL,
            status      TEXT NOT NULL DEFAULT 'provisional',
            source_best TEXT NOT NULL DEFAULT 'entity_output',
            updated_at  TEXT NOT NULL,
            PRIMARY KEY (term_key, context_key, translation)
        )
        '''
    )
    conn.execute(
        '''
        CREATE TABLE IF NOT EXISTS glossary_conflicts (
            issue_id       TEXT PRIMARY KEY,
            term_key       TEXT NOT NULL,
            context_key    TEXT NOT NULL,
            classification TEXT NOT NULL,
            blocking       INTEGER NOT NULL DEFAULT 1,
            open           INTEGER NOT NULL DEFAULT 1,
            updated_at     TEXT NOT NULL
        )
        '''
    )
    conn.execute(
        'CREATE INDEX IF NOT EXISTS idx_glossary_conflicts_open ON glossary_conflicts (open, blocking)'
    )
    conn.execute(
        '''
        CREATE TABLE IF NOT EXISTS glossary_components (
            component_id TEXT PRIMARY KEY,
            source_text  TEXT NOT NULL,
            translation  TEXT NOT NULL DEFAULT '',
            forms_json   TEXT NOT NULL DEFAULT '[]',
            status       TEXT NOT NULL DEFAULT 'candidate',
            updated_at   TEXT NOT NULL
        )
        '''
    )
    conn.execute(
        '''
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
        )
        '''
    )
    conn.execute(
        '''
        CREATE TABLE IF NOT EXISTS translation_memory (
            source_key  TEXT NOT NULL,
            context_key TEXT NOT NULL,
            source_text TEXT NOT NULL,
            translation TEXT NOT NULL,
            source_kind TEXT NOT NULL DEFAULT 'entity_output',
            updated_at  TEXT NOT NULL,
            PRIMARY KEY (source_key, context_key)
        )
        '''
    )
