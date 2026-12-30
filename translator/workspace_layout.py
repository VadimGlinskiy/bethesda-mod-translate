"""Workspace directory layout resolver supporting legacy v1 and clean v2 projects (A01.11).

Existing v1 work folders keep working untouched (never force-renamed).
New projects can initialize the clean v2 layout:
  source/original.xml
  state/{project.sqlite, tasks/, answers/, backups/}
  exports/{glossary.json, glossary_components.json, translations/}
  reports/{GLOSSARY_CONFLICTS.md, glossary_conflicts.json, translation_summary.json, quality_report.json}
  GLOSSARY.md, manifest.json, <Mod>_ru.xml
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

CURRENT_LAYOUT_VERSION = 2


@dataclass(frozen=True)
class WorkspaceLayout:
    root: Path
    version: int

    @property
    def manifest_json(self) -> Path:
        return self.root / 'manifest.json'

    @property
    def glossary_md(self) -> Path:
        return self.root / 'GLOSSARY.md'

    @property
    def source_dir(self) -> Path:
        return self.root / 'source' if self.version >= 2 else self.root

    @property
    def original_xml(self) -> Path:
        return self.root / 'source' / 'original.xml' if self.version >= 2 else self.root / 'orig_backup.xml'

    @property
    def state_dir(self) -> Path:
        return self.root / 'state'

    @property
    def db_path(self) -> Path:
        return self.root / 'state' / 'project.sqlite'

    @property
    def tasks_dir(self) -> Path:
        return self.root / 'state' / 'tasks'

    @property
    def answers_dir(self) -> Path:
        return self.root / 'state' / 'answers'

    @property
    def backups_dir(self) -> Path:
        return self.root / 'state' / 'backups'

    @property
    def exports_dir(self) -> Path:
        return self.root / 'exports' if self.version >= 2 else self.root

    @property
    def glossary_json(self) -> Path:
        return self.root / 'exports' / 'glossary.json' if self.version >= 2 else self.root / 'glossary.json'

    @property
    def glossary_components_json(self) -> Path:
        return (
            self.root / 'exports' / 'glossary_components.json'
            if self.version >= 2
            else self.root / 'glossary_components.json'
        )

    @property
    def translations_dir(self) -> Path:
        return self.root / 'exports' / 'translations' if self.version >= 2 else self.root / 'out'

    @property
    def reports_dir(self) -> Path:
        return self.root / 'reports'

    @property
    def conflicts_md(self) -> Path:
        return self.root / 'reports' / 'GLOSSARY_CONFLICTS.md'

    @property
    def conflicts_json(self) -> Path:
        return self.root / 'reports' / 'glossary_conflicts.json' if self.version >= 2 else self.root / 'glossary_conflicts.json'

    @property
    def summary_json(self) -> Path:
        return self.root / 'reports' / 'translation_summary.json'

    @property
    def quality_report_json(self) -> Path:
        return self.root / 'reports' / 'quality_report.json'


def detect_layout_version(work_dir: Path) -> int:
    """Return 2 for clean v2 layout, 1 for legacy work folders (never renames existing dirs)."""
    root = Path(work_dir)
    mp = root / 'manifest.json'
    if mp.is_file():
        try:
            data = json.loads(mp.read_text(encoding='utf-8'))
            if isinstance(data, dict) and str(data.get('layout_version', '')).isdecimal():
                return int(data['layout_version'])
        except (OSError, ValueError):
            pass
    if (root / 'source').is_dir() and (root / 'exports').is_dir():
        return 2
    return 1


def get_workspace_layout(work_dir: Path, *, version: int | None = None) -> WorkspaceLayout:
    root = Path(work_dir)
    ver = detect_layout_version(root) if version is None else int(version)
    return WorkspaceLayout(root=root, version=ver)


def init_v2_layout(work_dir: Path) -> WorkspaceLayout:
    """Create the clean v2 directory skeleton for a new translation project (A01.11)."""
    layout = get_workspace_layout(Path(work_dir), version=CURRENT_LAYOUT_VERSION)
    for d in (
        layout.source_dir,
        layout.state_dir,
        layout.tasks_dir,
        layout.answers_dir,
        layout.backups_dir,
        layout.exports_dir,
        layout.translations_dir,
        layout.reports_dir,
    ):
        d.mkdir(parents=True, exist_ok=True)
    return layout
