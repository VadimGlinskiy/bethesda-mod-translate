"""Project reliability: versioning, SQLite Backup API checkpoints, doctor, operation journal, relative paths, and mod identity (A02.2-A02.6)."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from translator.migrations.runner import CURRENT_SCHEMA_VERSION, get_schema_version

ENGINE_VERSION = '2.0.0'
PROTOCOL_VERSION = 2
DEFAULT_PROFILE_VERSION = 1

_SUFFIX_HEX_RE = re.compile(r'_[0-9A-Fa-f]{8}$')
_OP_STATES = ('planned', 'committed', 'published', 'verified')


@dataclass(frozen=True)
class ProjectVersions:
    engine_version: str = ENGINE_VERSION
    schema_version: int = CURRENT_SCHEMA_VERSION
    project_revision: int = 0
    source_revision: str = ''
    protocol_version: int = PROTOCOL_VERSION
    profile_version: int = DEFAULT_PROFILE_VERSION
    glossary_revision: int = 0


def check_schema_compatibility(db_schema_version: int, supported_schema_version: int = CURRENT_SCHEMA_VERSION) -> tuple[bool, str]:
    """Protect older engines from newer schemas and signal pending migrations (A02.2)."""
    if db_schema_version > supported_schema_version:
        return False, 'SCHEMA_TOO_NEW'
    if db_schema_version < supported_schema_version:
        return True, 'MIGRATION_REQUIRED'
    return True, 'OK'


def create_checkpoint(work_dir: Path, *, reason: str = 'manual') -> dict[str, Any]:
    """Create and integrity-verify a SQLite Backup API snapshot in state/backups/ (A02.3)."""
    root = Path(work_dir)
    db_path = root / 'state' / 'project.sqlite'
    if not db_path.is_file():
        return {'ok': False, 'error': f'missing {db_path}'}

    backups_dir = root / 'state' / 'backups'
    backups_dir.mkdir(parents=True, exist_ok=True)
    safe_reason = re.sub(r'[^A-Za-z0-9_\-]+', '_', reason).strip('_') or 'checkpoint'
    ts = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup_file = backups_dir / f'before_{safe_reason}_{ts}.sqlite'

    src = sqlite3.connect(str(db_path), timeout=30.0)
    dst = sqlite3.connect(str(backup_file))
    try:
        src.backup(dst)
        check_row = dst.execute('PRAGMA integrity_check').fetchone()
        integrity_ok = bool(check_row and str(check_row[0]).lower() == 'ok')
    finally:
        dst.close()
        src.close()

    if not integrity_ok:
        backup_file.unlink(missing_ok=True)
        return {'ok': False, 'error': 'backup_integrity_check_failed'}

    manifest_path = backups_dir / 'backup_manifest.json'
    entries: list[dict[str, Any]] = []
    if manifest_path.is_file():
        try:
            loaded = json.loads(manifest_path.read_text(encoding='utf-8'))
            if isinstance(loaded, list):
                entries = loaded
        except (OSError, ValueError):
            entries = []
    entry = {
        'file': backup_file.name,
        'reason': safe_reason,
        'created_at': datetime.now(timezone.utc).isoformat(),
        'size_bytes': backup_file.stat().st_size,
        'integrity': 'ok',
    }
    entries.append(entry)
    tmp = manifest_path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(entries, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    tmp.replace(manifest_path)
    return {'ok': True, 'backup_file': str(backup_file), 'entry': entry}


def _ensure_journal_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        '''
        CREATE TABLE IF NOT EXISTS operation_journal (
            op_id        TEXT PRIMARY KEY,
            op_kind      TEXT NOT NULL,
            status       TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',
            updated_at   TEXT NOT NULL
        )
        '''
    )


def record_operation_step(
    conn: sqlite3.Connection,
    op_id: str,
    op_kind: str,
    status: str,
    payload: dict[str, Any] | None = None,
) -> None:
    """Record idempotent operation state: planned -> committed -> published -> verified (A02.4)."""
    if status not in _OP_STATES:
        raise ValueError(f'invalid operation status: {status!r}')
    _ensure_journal_table(conn)
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        'INSERT INTO operation_journal (op_id, op_kind, status, payload_json, updated_at) '
        'VALUES (?, ?, ?, ?, ?) '
        'ON CONFLICT(op_id) DO UPDATE SET '
        'status=excluded.status, payload_json=excluded.payload_json, updated_at=excluded.updated_at',
        (op_id, op_kind, status, json.dumps(payload or {}, ensure_ascii=False), now),
    )


def find_incomplete_operations(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return operations stuck in planned or committed state (A02.4)."""
    _ensure_journal_table(conn)
    rows = conn.execute(
        "SELECT op_id, op_kind, status, payload_json, updated_at "
        "FROM operation_journal WHERE status IN ('planned', 'committed') ORDER BY updated_at"
    ).fetchall()
    return [
        {
            'op_id': str(oid),
            'op_kind': str(ok),
            'status': str(st),
            'payload': json.loads(pj) if pj else {},
            'updated_at': str(ua),
        }
        for oid, ok, st, pj, ua in rows
    ]


def to_project_relative(work_dir: Path, target_path: Path | str) -> str:
    """Store internal paths relative to project root for full portability (A02.5)."""
    root = Path(work_dir).resolve()
    tp = Path(target_path)
    if not tp.is_absolute():
        return tp.as_posix()
    try:
        return tp.resolve().relative_to(root).as_posix()
    except ValueError:
        return str(tp)


def resolve_project_path(work_dir: Path, stored_path: str) -> Path:
    """Resolve relative internal paths against current project root (A02.5)."""
    tp = Path(stored_path)
    if tp.is_absolute():
        return tp
    return (Path(work_dir) / tp).resolve()


@dataclass(frozen=True)
class ModIdentity:
    project_id: str
    mod_id: str
    source_id: str
    content_hash: str


def compute_mod_identity(mod_xml: Path | str, *, source_sha256: str = '') -> ModIdentity:
    """Compute stable mod_id / source_id / project_id independent of EET export suffix (A02.6)."""
    stem = Path(mod_xml).stem
    logical_name = _SUFFIX_HEX_RE.sub('', stem).strip().casefold()
    mod_id = 'mod_' + hashlib.sha256(logical_name.encode('utf-8')).hexdigest()[:12]
    src_hash = source_sha256.strip().lower()
    source_id = 'src_' + (src_hash[:16] if src_hash else hashlib.sha256(stem.encode('utf-8')).hexdigest()[:16])
    project_id = 'prj_' + hashlib.sha256(f'{mod_id}:{source_id}'.encode('utf-8')).hexdigest()[:16]
    return ModIdentity(project_id=project_id, mod_id=mod_id, source_id=source_id, content_hash=src_hash)


def find_matching_projects(projects_root: Path, *, mod_id: str, source_id: str = '') -> dict[str, Any]:
    """Locate matching project folders by mod_id/source_id without conflating distinct mods (A02.6)."""
    root = Path(projects_root)
    if not root.is_dir():
        return {'status': 'none', 'candidates': []}
    exact: list[dict[str, str]] = []
    same_mod: list[dict[str, str]] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        mp = child / 'manifest.json'
        if not mp.is_file():
            continue
        try:
            mf = json.loads(mp.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if not isinstance(mf, dict):
            continue
        if mf.get('mod_id') == mod_id:
            item = {'work': str(child), 'mod_id': mod_id, 'source_id': str(mf.get('source_id') or '')}
            if source_id and mf.get('source_id') == source_id:
                exact.append({**item, 'match': 'exact_mod_and_source'})
            else:
                same_mod.append({**item, 'match': 'same_mod_different_source'})
    if len(exact) == 1:
        return {'status': 'exact', 'candidates': exact}
    candidates = exact + same_mod
    if not candidates:
        return {'status': 'none', 'candidates': []}
    return {'status': 'ambiguous', 'candidates': candidates}


def run_doctor(work_dir: Path, *, repair: bool = False) -> dict[str, Any]:
    """Diagnose project health, SQLite integrity, schema, incomplete ops, and backups (A02.3)."""
    root = Path(work_dir)
    issues: list[dict[str, str]] = []
    repairs: list[str] = []
    db_path = root / 'state' / 'project.sqlite'

    if not db_path.is_file():
        return {
            'ok': False,
            'work': str(root),
            'issues': [{'code': 'MISSING_DB', 'detail': str(db_path)}],
            'repairs': [],
            'backups_count': 0,
            'incomplete_operations': [],
        }

    conn = sqlite3.connect(str(db_path), timeout=30.0)
    try:
        ic = conn.execute('PRAGMA integrity_check').fetchone()
        integrity_ok = bool(ic and str(ic[0]).lower() == 'ok')
        if not integrity_ok:
            issues.append({'code': 'SQLITE_CORRUPT', 'detail': str(ic[0] if ic else 'unknown')})

        db_ver = get_schema_version(conn)
        compat_ok, compat_code = check_schema_compatibility(db_ver, CURRENT_SCHEMA_VERSION)
        if not compat_ok:
            issues.append({'code': compat_code, 'detail': f'db={db_ver}, supported={CURRENT_SCHEMA_VERSION}'})
        elif compat_code == 'MIGRATION_REQUIRED':
            issues.append({'code': compat_code, 'detail': f'db={db_ver} < {CURRENT_SCHEMA_VERSION}'})

        inc_ops = find_incomplete_operations(conn)
        if inc_ops:
            issues.append({'code': 'INCOMPLETE_OPERATIONS', 'detail': f'{len(inc_ops)} operation(s) pending'})

        if repair and integrity_ok:
            # Safe repair: remove expired term leases if table exists
            has_leases = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='glossary_term_leases'"
            ).fetchone()
            if has_leases is not None:
                import time
                cur = conn.execute('DELETE FROM glossary_term_leases WHERE lease_until <= ?', (time.time(),))
                if cur.rowcount:
                    repairs.append(f'removed_{cur.rowcount}_expired_term_leases')
            conn.commit()
    finally:
        conn.close()

    if not (root / 'manifest.json').is_file():
        issues.append({'code': 'MISSING_MANIFEST', 'detail': 'manifest.json not found'})

    backups_manifest = root / 'state' / 'backups' / 'backup_manifest.json'
    backups_count = 0
    if backups_manifest.is_file():
        try:
            loaded = json.loads(backups_manifest.read_text(encoding='utf-8'))
            if isinstance(loaded, list):
                backups_count = len(loaded)
        except (OSError, ValueError):
            issues.append({'code': 'CORRUPT_BACKUP_MANIFEST', 'detail': str(backups_manifest)})

    return {
        'ok': not any(i['code'] in ('SQLITE_CORRUPT', 'SCHEMA_TOO_NEW', 'MISSING_DB') for i in issues),
        'work': str(root),
        'versions': asdict(ProjectVersions(schema_version=db_ver)),
        'integrity_ok': integrity_ok,
        'backups_count': backups_count,
        'incomplete_operations': inc_ops,
        'issues': issues,
        'repairs': repairs,
    }
