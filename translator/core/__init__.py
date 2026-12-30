"""Canonical shared translator core namespace (A01.10, A04.1).

Re-exports the game-independent engine modules so all 6 standalone repos share
one clean import boundary without requiring any external package installation.
"""
from __future__ import annotations

from translator import (
    cli_protocol,
    domain_model,
    exact_reuse,
    glossary_auto_resolve,
    glossary_classifier,
    glossary_history,
    glossary_review_batch,
    glossary_store,
    glossary_view,
    migrations,
    project_reliability,
    project_state_machine,
    work_maintenance,
    workflow_metrics,
    workspace_layout,
)

__all__ = [
    'cli_protocol',
    'domain_model',
    'exact_reuse',
    'glossary_auto_resolve',
    'glossary_classifier',
    'glossary_history',
    'glossary_review_batch',
    'glossary_store',
    'glossary_view',
    'migrations',
    'project_reliability',
    'project_state_machine',
    'work_maintenance',
    'workflow_metrics',
    'workspace_layout',
]
