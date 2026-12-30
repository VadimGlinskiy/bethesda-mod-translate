"""Lightweight append-only workflow metrics logger (G04.24).

Stores only numeric aggregates, event names, IDs, and timing — NEVER full translation texts.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def append_workflow_metric(work_dir: Path, event: str, payload: dict[str, Any] | None = None) -> None:
    """Append one compact JSONL line to <work_dir>/reports/workflow_metrics.jsonl."""
    try:
        reports_dir = Path(work_dir) / 'reports'
        reports_dir.mkdir(parents=True, exist_ok=True)
        entry: dict[str, Any] = {
            'ts': datetime.now(timezone.utc).isoformat(),
            'event': str(event),
        }
        if payload:
            for k, v in payload.items():
                if k in ('translations', 'original', 'target', 'targets', 'text'):
                    continue
                entry[k] = v
        with (reports_dir / 'workflow_metrics.jsonl').open('a', encoding='utf-8') as fh:
            fh.write(json.dumps(entry, ensure_ascii=False, separators=(',', ':')) + '\n')
    except OSError:
        pass
