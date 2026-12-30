"""Unified CLI response envelope, machine-readable error codes, bulk dry-run/apply guard, and output formatter (A05.1-A05.4)."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any

PROTOCOL_VERSION = 2


class ErrorCode(str, Enum):
    SOURCE_CHANGED = 'SOURCE_CHANGED'
    PROJECT_AMBIGUOUS = 'PROJECT_AMBIGUOUS'
    SCHEMA_TOO_NEW = 'SCHEMA_TOO_NEW'
    MIGRATION_FAILED = 'MIGRATION_FAILED'
    STALE_DISPATCH = 'STALE_DISPATCH'
    LEASE_EXPIRED = 'LEASE_EXPIRED'
    GLOSSARY_CONFLICT = 'GLOSSARY_CONFLICT'
    OUTPUT_OUTDATED = 'OUTPUT_OUTDATED'
    ENCODING_UNSUPPORTED = 'ENCODING_UNSUPPORTED'
    VALIDATION_FAILED = 'VALIDATION_FAILED'


class OutputMode(str, Enum):
    JSON = 'json'
    HUMAN = 'human'
    QUIET = 'quiet'
    VERBOSE = 'verbose'


def make_error(
    code: ErrorCode | str,
    message: str,
    *,
    retryable: bool = False,
    auto_fixable: bool = False,
    recommended_action: str = '',
    report_path: str = '',
) -> dict[str, Any]:
    """Build a structured machine-readable error entry (A05.2)."""
    code_val = code.value if isinstance(code, ErrorCode) else str(code)
    return {
        'code': code_val,
        'message': str(message),
        'retryable': bool(retryable),
        'auto_fixable': bool(auto_fixable),
        'recommended_action': str(recommended_action),
        'report_path': str(report_path),
    }


def build_response(
    *,
    ok: bool,
    state: str = '',
    project_id: str = '',
    revision: int = 0,
    next_action: dict[str, Any] | None = None,
    warnings: list[Any] | None = None,
    errors: list[dict[str, Any]] | None = None,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the canonical protocol_version=2 CLI JSON response envelope (A05.1)."""
    env: dict[str, Any] = {
        'protocol_version': PROTOCOL_VERSION,
        'ok': bool(ok),
        'state': str(state),
        'project_id': str(project_id),
        'revision': int(revision),
        'next_action': next_action or {},
        'warnings': list(warnings or []),
        'errors': list(errors or []),
    }
    if data:
        env['data'] = dict(data)
    return env


@dataclass(frozen=True)
class BulkPlan:
    operation: str
    expected_revision: int
    planned_count: int
    summary: str = ''


def resolve_apply_mode(*, dry_run: bool = False, apply: bool = False) -> bool:
    """Return True only when --apply is explicitly requested without --dry-run (A05.3)."""
    if dry_run:
        return False
    return bool(apply)


def verify_plan_unchanged(plan: BulkPlan, current_revision: int) -> tuple[bool, dict[str, Any] | None]:
    """Fail closed if project state changed between --dry-run plan and --apply (A05.3)."""
    if int(current_revision) != int(plan.expected_revision):
        return False, make_error(
            ErrorCode.STALE_DISPATCH,
            f'Project revision changed from {plan.expected_revision} to {current_revision} after plan calculation',
            retryable=True,
            recommended_action=f'Re-run {plan.operation} --dry-run before --apply',
        )
    return True, None


def format_output(response: dict[str, Any], mode: OutputMode | str = OutputMode.JSON) -> str:
    """Format CLI response according to agent vs human output mode (A05.4)."""
    m = mode if isinstance(mode, OutputMode) else OutputMode(str(mode).lower())
    if m == OutputMode.JSON:
        return json.dumps(response, ensure_ascii=False, separators=(',', ':'))
    if m == OutputMode.VERBOSE:
        return json.dumps(response, ensure_ascii=False, indent=2)
    if m == OutputMode.QUIET:
        if response.get('ok'):
            return 'OK'
        errs = response.get('errors') or []
        return f"ERROR: {errs[0].get('code', 'FAILED')}" if errs else 'ERROR'
    # HUMAN mode
    status = 'OK' if response.get('ok') else 'ERROR'
    lines = [f"[{status}] state={response.get('state') or 'unknown'} rev={response.get('revision', 0)}"]
    na = response.get('next_action') or {}
    if na.get('type') or na.get('action'):
        lines.append(f"Next: {na.get('type') or na.get('action')}")
    for e in response.get('errors') or []:
        lines.append(f"Error [{e.get('code')}]: {e.get('message')}")
    for w in response.get('warnings') or []:
        lines.append(f"Warning: {w}")
    return '\n'.join(lines)
