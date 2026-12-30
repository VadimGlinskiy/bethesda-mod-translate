"""Formal project lifecycle state machine (A02.1).

Single source of truth for allowed operations, next command, recoverability,
and transition rules shared by progress, start, next-task, submit-task, and finalize.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class ProjectPhase(str, Enum):
    NEW = 'NEW'
    PREPARING = 'PREPARING'
    READY = 'READY'
    TRANSLATING = 'TRANSLATING'
    REVIEW_REQUIRED = 'REVIEW_REQUIRED'
    READY_TO_FINALIZE = 'READY_TO_FINALIZE'
    FINALIZING = 'FINALIZING'
    COMPLETE = 'COMPLETE'
    COMPLETE_PARTIAL = 'COMPLETE_PARTIAL'
    MIGRATION_REQUIRED = 'MIGRATION_REQUIRED'
    RECOVERY_REQUIRED = 'RECOVERY_REQUIRED'
    SOURCE_CHANGED = 'SOURCE_CHANGED'
    BLOCKED = 'BLOCKED'


ALLOWED_ACTIONS: dict[ProjectPhase, frozenset[str]] = {
    ProjectPhase.NEW: frozenset({'prepare', 'start'}),
    ProjectPhase.PREPARING: frozenset({'doctor', 'start'}),
    ProjectPhase.READY: frozenset({'next-task', 'start', 'progress', 'doctor'}),
    ProjectPhase.TRANSLATING: frozenset({'next-task', 'submit-task', 'progress', 'doctor', 'glossary-lookup'}),
    ProjectPhase.REVIEW_REQUIRED: frozenset({
        'glossary-auto-resolve', 'glossary-review-next', 'glossary-review-submit',
        'glossary-sync', 'glossary-lookup', 'progress', 'doctor',
    }),
    ProjectPhase.READY_TO_FINALIZE: frozenset({'finalize', 'apply', 'verify-output', 'glossary-sync', 'progress', 'doctor'}),
    ProjectPhase.FINALIZING: frozenset({'verify-output', 'progress', 'doctor'}),
    ProjectPhase.COMPLETE: frozenset({'progress', 'verify-output', 'glossary-render', 'glossary-lookup', 'doctor', 'update-preview', 'update'}),
    ProjectPhase.COMPLETE_PARTIAL: frozenset({'progress', 'verify-output', 'glossary-render', 'glossary-lookup', 'doctor', 'next-task'}),
    ProjectPhase.MIGRATION_REQUIRED: frozenset({'glossary-migrate', 'start', 'doctor'}),
    ProjectPhase.RECOVERY_REQUIRED: frozenset({'doctor', 'start', 'glossary-rollback'}),
    ProjectPhase.SOURCE_CHANGED: frozenset({'update-preview', 'update', 'progress', 'doctor'}),
    ProjectPhase.BLOCKED: frozenset({'doctor', 'progress'}),
}

NEXT_COMMAND: dict[ProjectPhase, str] = {
    ProjectPhase.NEW: 'start',
    ProjectPhase.PREPARING: 'doctor',
    ProjectPhase.READY: 'next-task',
    ProjectPhase.TRANSLATING: 'next-task',
    ProjectPhase.REVIEW_REQUIRED: 'glossary-review-next',
    ProjectPhase.READY_TO_FINALIZE: 'finalize',
    ProjectPhase.FINALIZING: 'verify-output',
    ProjectPhase.COMPLETE: 'done',
    ProjectPhase.COMPLETE_PARTIAL: 'done',
    ProjectPhase.MIGRATION_REQUIRED: 'glossary-migrate',
    ProjectPhase.RECOVERY_REQUIRED: 'doctor --repair',
    ProjectPhase.SOURCE_CHANGED: 'update-preview',
    ProjectPhase.BLOCKED: 'doctor',
}

_AUTO_RECOVERABLE = frozenset({
    ProjectPhase.MIGRATION_REQUIRED,
    ProjectPhase.RECOVERY_REQUIRED,
    ProjectPhase.PREPARING,
})

_NEEDS_AGENT = frozenset({
    ProjectPhase.READY,
    ProjectPhase.TRANSLATING,
    ProjectPhase.REVIEW_REQUIRED,
    ProjectPhase.READY_TO_FINALIZE,
    ProjectPhase.SOURCE_CHANGED,
    ProjectPhase.BLOCKED,
})


@dataclass(frozen=True)
class ProjectStateDecision:
    phase: ProjectPhase
    allowed_actions: tuple[str, ...]
    next_command: str
    auto_recoverable: bool
    needs_agent: bool
    reason: str = ''


def is_action_allowed(phase: ProjectPhase, action: str) -> bool:
    return action in ALLOWED_ACTIONS.get(phase, frozenset())


def resolve_project_phase(
    work_dir: Path,
    *,
    schema_version: int | None = None,
    current_schema_version: int = 4,
    source_changed: bool = False,
    pending_records: int = 0,
    blocking_conflicts: int = 0,
    mandatory_reviews: int = 0,
    output_exists: bool = False,
    output_stale: bool = False,
    partial_only: bool = False,
    corrupted: bool = False,
) -> ProjectStateDecision:
    """Resolve the single canonical ProjectPhase from objective project signals."""
    root = Path(work_dir)
    reason = ''
    if corrupted:
        phase, reason = ProjectPhase.RECOVERY_REQUIRED, 'corrupted_state'
    elif not root.is_dir() or not (root / 'state' / 'project.sqlite').is_file():
        phase, reason = ProjectPhase.NEW, 'missing_project_db'
    elif schema_version is not None and schema_version > current_schema_version:
        phase, reason = ProjectPhase.BLOCKED, 'schema_too_new'
    elif schema_version is not None and schema_version < current_schema_version:
        phase, reason = ProjectPhase.MIGRATION_REQUIRED, f'schema_v{schema_version}_to_v{current_schema_version}'
    elif source_changed:
        phase, reason = ProjectPhase.SOURCE_CHANGED, 'source_xml_sha256_changed'
    elif mandatory_reviews > 0:
        phase, reason = ProjectPhase.REVIEW_REQUIRED, 'mandatory_review_pending'
    elif pending_records > 0:
        phase, reason = ProjectPhase.TRANSLATING, f'{pending_records}_pending_records'
    elif blocking_conflicts > 0:
        phase, reason = ProjectPhase.REVIEW_REQUIRED, f'{blocking_conflicts}_blocking_glossary_conflicts'
    elif not output_exists or output_stale:
        phase, reason = ProjectPhase.READY_TO_FINALIZE, 'output_missing_or_stale'
    elif partial_only:
        phase, reason = ProjectPhase.COMPLETE_PARTIAL, 'partial_category_complete'
    else:
        phase, reason = ProjectPhase.COMPLETE, 'output_current'

    return ProjectStateDecision(
        phase=phase,
        allowed_actions=tuple(sorted(ALLOWED_ACTIONS[phase])),
        next_command=NEXT_COMMAND[phase],
        auto_recoverable=phase in _AUTO_RECOVERABLE,
        needs_agent=phase in _NEEDS_AGENT,
        reason=reason,
    )
