"""Migration runner with SQLite Backup API safety snapshots (A01.1)."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from translator.migrations import (
    v001_initial,
    v002_glossary_storage,
    v003_glossary_evidence,
    v004_glossary_decisions,
)

MIGRATIONS: list[tuple[int, str, Callable[[sqlite3.Connection], None]]] = [
    (1, 'v001_initial', v001_initial.upgrade),
    (2, 'v002_glossary_storage', v002_glossary_storage.upgrade),
    (3, 'v003_glossary_evidence', v003_glossary_evidence.upgrade),
    (4, 'v004_glossary_decisions', v004_glossary_decisions.upgrade),
]

CURRENT_SCHEMA_VERSION: int = MIGRATIONS[-1][0]


def _ensure_migrations_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        '''
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version    INTEGER PRIMARY KEY,
            name       TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
        '''
    )


def _create_sqlite_backup(conn: sqlite3.Connection, work_dir: Path, target_version: int) -> str:
    backups_dir = Path(work_dir) / 'state' / 'backups'
    backups_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup_path = backups_dir / f'before_migration_v{target_version:03d}_{ts}.sqlite'
    dst = sqlite3.connect(str(backup_path))
    try:
        conn.backup(dst)
    finally:
        dst.close()
    return str(backup_path)


def get_schema_version(conn: sqlite3.Connection) -> int:
    _ensure_migrations_table(conn)
    row = conn.execute('SELECT COALESCE(MAX(version), 0) FROM schema_migrations').fetchone()
    return int(row[0] or 0) if row else 0


def run_migrations(
    conn: sqlite3.Connection,
    work_dir: Path | None = None,
    *,
    backup: bool = True,
) -> dict[str, Any]:
    """Apply all pending versioned migrations in order inside explicit transactions.

    Raises RuntimeError('SCHEMA_TOO_NEW: ...') if DB version exceeds CURRENT_SCHEMA_VERSION.
    """
    _ensure_migrations_table(conn)
    current = get_schema_version(conn)
    if current > CURRENT_SCHEMA_VERSION:
        raise RuntimeError(
            f'SCHEMA_TOO_NEW: database schema version {current} > supported {CURRENT_SCHEMA_VERSION}'
        )

    pending = [(v, name, fn) for v, name, fn in MIGRATIONS if v > current]
    if not pending:
        return {
            'previous_version': current,
            'current_version': current,
            'applied': [],
            'backup_path': '',
        }

    backup_path = ''
    if backup and work_dir is not None:
        db_file = Path(work_dir) / 'state' / 'project.sqlite'
        if db_file.is_file():
            backup_path = _create_sqlite_backup(conn, Path(work_dir), pending[0][0])

    applied: list[str] = []
    now = datetime.now(timezone.utc).isoformat()
    for version, name, fn in pending:
        conn.execute('BEGIN IMMEDIATE')
        try:
            fn(conn)
            conn.execute(
                'INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)',
                (version, name, now),
            )
            conn.commit()
            applied.append(name)
        except Exception:
            conn.rollback()
            raise

    return {
        'previous_version': current,
        'current_version': pending[-1][0],
        'applied': applied,
        'backup_path': backup_path,
    }
