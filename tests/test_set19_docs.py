"""SET-19: install docs ship in the bundle, every relative link resolves, agent ids exist."""
from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from translator.setup.bundle import SKILL_BUNDLE_FILES, install_skill_bundle
from translator.setup.registry import CLIENT_REGISTRY

REPO_ROOT = Path(__file__).resolve().parents[1]

INSTALL_DOCS = [
    Path("INSTALL.md"),
    Path("docs/install/README.md"),
    Path("docs/CLIENTS.md"),
    Path("docs/INSTALL_LAYOUT.md"),
]

_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
_EXTERNAL_PREFIXES = ("http://", "https://", "mailto:", "tel:")


def _relative_links(md_path: Path) -> list[str]:
    text = md_path.read_text(encoding="utf-8")
    links: list[str] = []
    for raw in _LINK_RE.findall(text):
        target = raw.strip().split()[0] if raw.strip() else raw.strip()
        if not target or target.startswith(_EXTERNAL_PREFIXES) or target.startswith("#"):
            continue
        target = target.split("#", 1)[0].split("?", 1)[0]
        if target:
            links.append(target)
    return links


def _assert_links_resolve(root: Path, docs: list[Path], case: unittest.TestCase) -> None:
    for rel in docs:
        md = root / rel
        case.assertTrue(md.is_file(), f"missing doc: {rel}")
        for link in _relative_links(md):
            resolved = (md.parent / link).resolve()
            case.assertTrue(
                resolved.exists(),
                f"broken link in {rel}: {link} -> {resolved}",
            )


class Set19DocsTests(unittest.TestCase):
    def test_install_docs_present_and_links_resolve_in_repo(self) -> None:
        _assert_links_resolve(REPO_ROOT, INSTALL_DOCS, self)

    def test_documented_agent_ids_are_registered(self) -> None:
        text = (REPO_ROOT / "INSTALL.md").read_text(encoding="utf-8")
        for cid in CLIENT_REGISTRY:
            self.assertIn(f"`{cid}`", text, f"INSTALL.md must list agent id {cid}")

    def test_install_docs_are_part_of_bundle(self) -> None:
        for rel in INSTALL_DOCS:
            self.assertIn(rel.as_posix(), SKILL_BUNDLE_FILES, f"{rel} must ship in the skill bundle")

    def test_links_resolve_inside_installed_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "skill"
            res = install_skill_bundle(REPO_ROOT, target, engine_command=["python", "bethesda_translate.py"])
            self.assertTrue(res["ok"], res)
            _assert_links_resolve(target, INSTALL_DOCS, self)


if __name__ == "__main__":
    unittest.main()
