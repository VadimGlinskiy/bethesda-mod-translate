from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TASK_MARKER = re.compile(
    r"\b(?:SET|TOK|FINAL|SUP|PLG|BMT|FIX|DESK|WM)-\d{1,3}(?:\.\d+)?\b"
    r"|\b(?:G0[1-4]|E0[1-9])(?:\.\d+)?\b"
    r"|\bQA-[A-Z]+-?\d{1,3}(?:\.\d+)?\b"
    r"|\bP[0-3]\s*[·:-]"
)
DATE_MARKER = re.compile(
    r"\b20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}\b"
    r"|\b\d{1,2}[-/.]\d{1,2}[-/.]20\d{2}\b"
)
DOC_PATHS = (
    ROOT / "README.md",
    ROOT / "INSTALL.md",
    ROOT / "SKILL.md",
    ROOT / "docs",
    ROOT / "contracts",
    ROOT / "packaging" / "compatibility_matrix.json",
    ROOT / "reports",
)
TASK_PLAN_NAMES = {"TASKS.md", "UNIFIED_TASKS.md", "PLUGIN_TRANSLATION_TASKS.md", "ROADMAP.md"}


def documentation_files() -> list[Path]:
    files: set[Path] = set()
    for path in DOC_PATHS:
        if path.is_file():
            if path.name not in TASK_PLAN_NAMES and path.suffix.lower() in {".md", ".html", ".json"}:
                files.add(path)
        elif path.is_dir():
            for candidate in path.rglob("*"):
                if (
                    candidate.is_file()
                    and candidate.name not in TASK_PLAN_NAMES
                    and candidate.suffix.lower() in {".md", ".html", ".json"}
                ):
                    files.add(candidate)
    return sorted(files)


class DocumentationHygieneTests(unittest.TestCase):
    def test_docs_and_reports_have_no_task_labels_or_editorial_dates(self) -> None:
        violations: list[str] = []
        for path in documentation_files():
            relative_path = path.relative_to(ROOT).as_posix()
            if TASK_MARKER.search(relative_path):
                violations.append(f"{relative_path}: task label in filename")
            if DATE_MARKER.search(relative_path):
                violations.append(f"{relative_path}: date in filename")
            for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if TASK_MARKER.search(line):
                    violations.append(f"{path.relative_to(ROOT)}:{line_number}: task label")
                if DATE_MARKER.search(line):
                    violations.append(f"{path.relative_to(ROOT)}:{line_number}: editorial date")
        self.assertEqual(violations, [], "\n".join(violations))


if __name__ == "__main__":
    unittest.main()
