"""Versioned SQLite schema migrations with automatic backup (A01.1)."""
from __future__ import annotations

from translator.migrations.runner import CURRENT_SCHEMA_VERSION, run_migrations

__all__ = ['CURRENT_SCHEMA_VERSION', 'run_migrations']
