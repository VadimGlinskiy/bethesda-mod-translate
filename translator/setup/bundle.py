"""Self-contained skill bundle installation and verification (SET-01)."""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SKILL_BUNDLE_FILES: tuple[str, ...] = (
    "SKILL.md",
    "INSTALL.md",
    "references/skyrim.md",
    "references/fallout4.md",
    "references/fallout3.md",
    "references/vegas.md",
    "references/oblivion.md",
    "references/morrowind.md",
    "docs/MCP_SETUP.md",
    "docs/CLIENTS.md",
    "docs/INSTALL_LAYOUT.md",
    "docs/install/README.md",
    "docs/PLUGIN_WORKFLOW.md",
    "docs/REFERENCE.md",
    "contracts/mcp_tools.md",
)

_MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]*)?\)")
_SKILL_VERSION_RE = re.compile(r'^version:\s*["\']?([^"\'\n#]+)', re.MULTILINE)


def read_skill_version(skill_dir: Path) -> str:
    """Read the semver-ish `version:` field from an installed/source SKILL.md (SET-15)."""
    skill_md = Path(skill_dir) / "SKILL.md"
    if not skill_md.is_file():
        return ""
    try:
        head = skill_md.read_text(encoding="utf-8", errors="replace")[:2000]
    except OSError:
        return ""
    match = _SKILL_VERSION_RE.search(head)
    return match.group(1).strip() if match else ""


def find_broken_local_links(skill_dir: Path) -> list[dict[str, str]]:
    """Verify every relative markdown link in SKILL.md resolves inside skill_dir."""
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return [{"source": "SKILL.md", "target": "SKILL.md", "reason": "missing_skill_md"}]
    text = skill_md.read_text(encoding="utf-8", errors="replace")
    broken: list[dict[str, str]] = []
    for match in _MD_LINK_RE.finditer(text):
        raw = match.group(1).strip()
        if not raw or "://" in raw or raw.startswith(("mailto:", "file:")):
            continue
        target = (skill_dir / raw).resolve()
        try:
            target.relative_to(skill_dir.resolve())
        except ValueError:
            broken.append({"source": "SKILL.md", "target": raw, "reason": "escapes_skill_dir"})
            continue
        if not target.exists():
            broken.append({"source": "SKILL.md", "target": raw, "reason": "missing_target"})
    return broken


def verify_skill_bundle(target_skill_dir: Path) -> dict[str, Any]:
    """Read-only check of an installed self-contained skill bundle."""
    skill_dir = Path(target_skill_dir)
    if not skill_dir.exists():
        return {
            "status": "not_installed",
            "skill_dir": str(skill_dir),
            "missing_files": list(SKILL_BUNDLE_FILES),
            "broken_links": [],
            "engine_meta": None,
        }
    missing = [rel for rel in SKILL_BUNDLE_FILES if not (skill_dir / rel).is_file()]
    broken_links = find_broken_local_links(skill_dir)
    engine_meta: dict[str, Any] | None = None
    engine_json = skill_dir / "engine.json"
    if engine_json.is_file():
        try:
            engine_meta = json.loads(engine_json.read_text(encoding="utf-8"))
        except Exception:
            engine_meta = {"error": "corrupt_engine_json"}
    if not missing and not broken_links and (engine_meta is None or "error" not in engine_meta):
        status = "ready"
    elif (skill_dir / "SKILL.md").is_file():
        status = "incomplete"
    else:
        status = "broken"
    return {
        "status": status,
        "skill_dir": str(skill_dir),
        "missing_files": missing,
        "broken_links": broken_links,
        "engine_meta": engine_meta,
    }


def install_skill_bundle(
    repo_root: Path,
    target_skill_dir: Path,
    *,
    engine_command: list[str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Copy the self-contained skill bundle to target_skill_dir and record engine.json."""
    src_root = Path(repo_root).resolve()
    dst_root = Path(target_skill_dir).resolve()
    missing_src = [rel for rel in SKILL_BUNDLE_FILES if not (src_root / rel).is_file()]
    if missing_src:
        return {
            "ok": False,
            "error": {"code": "bundle_source_incomplete", "message": f"Missing source files: {', '.join(missing_src)}"},
            "missing_source": missing_src,
        }

    planned_files = [str(dst_root / rel) for rel in SKILL_BUNDLE_FILES] + [str(dst_root / "engine.json")]
    engine_meta: dict[str, Any] = {
        "schema_version": 1,
        "name": "bethesda-mod-translate",
        "skill_version": read_skill_version(src_root),
        "engine_root": str(src_root),
        "engine_command": list(engine_command or []),
        "bundle_files": list(SKILL_BUNDLE_FILES),
        "installed_at": datetime.now(timezone.utc).isoformat(),
    }

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "skill_dir": str(dst_root),
            "planned_files": planned_files,
            "engine_meta": engine_meta,
        }

    dst_root.mkdir(parents=True, exist_ok=True)
    for rel in SKILL_BUNDLE_FILES:
        src = src_root / rel
        dst = dst_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    engine_json = dst_root / "engine.json"
    tmp = engine_json.with_name(engine_json.name + ".tmp")
    tmp.write_text(json.dumps(engine_meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(engine_json)

    check = verify_skill_bundle(dst_root)
    return {
        "ok": check["status"] == "ready",
        "dry_run": False,
        "skill_dir": str(dst_root),
        "verification": check,
        "engine_meta": engine_meta,
    }
