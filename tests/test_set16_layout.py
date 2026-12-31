"""SET-16: runtime/data separation, known-work registry, suffixed-copy grouping, continuity."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from translator.service import inspect_project
from translator.setup.install_layout import (
    WorkspaceRegistry,
    discover_grouped,
    group_work_candidates,
    parse_suffixed_name,
    resolve_layout,
)
from translator.setup.lifecycle import run_upgrade
from translator.setup.bundle import install_skill_bundle
from translator.setup.config_editor import update_jsonc_mcp
from translator.setup.registry import get_client_spec

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVER = "bethesda-mod-translate"


def _hash_tree(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*")) if p.is_file()
    }


def _make_work(work: Path, *, key: str, project_id: str) -> None:
    (work / "state").mkdir(parents=True)
    (work / "out").mkdir(parents=True)
    (work / "manifest.json").write_text(json.dumps({
        "game": "fallout4",
        "project_id": project_id,
        "logical_mod_key": key,
        "source_xml_sha256": "b" * 64,
    }), encoding="utf-8")
    db = work / "state" / "project.sqlite"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO meta VALUES ('project_id', ?)", (project_id,))
    conn.execute("INSERT INTO meta VALUES ('game', 'fallout4')")
    conn.commit()
    conn.close()
    (work / "state" / "glossary_decisions.json").write_text("[]", encoding="utf-8")
    (work / "out" / "ent_1.json").write_text('{"1": "Ящик"}', encoding="utf-8")


class LayoutResolutionTests(unittest.TestCase):
    def test_source_run_keeps_repo_local_layout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            repo.mkdir()
            layout = resolve_layout(repo_root=repo, env={})
            self.assertEqual(layout.data_root, repo.resolve())
            self.assertEqual(layout.work_root, (repo / "work").resolve())
            self.assertEqual(layout.registry_path, (repo / "work" / "known_workspaces.json").resolve())

    def test_installed_mode_uses_localappdata_and_override_wins(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            local = root / "LocalAppData"
            env = {"LOCALAPPDATA": str(local), "BMT_INSTALLED": "1"}
            layout = resolve_layout(repo_root=root / "runtime" / "app", env=env, frozen=True)
            self.assertEqual(layout.data_root, (local / "BethesdaModTranslate").resolve())
            self.assertTrue(str(layout.work_root).startswith(str(layout.data_root)))
            self.assertNotEqual(layout.runtime_root, layout.data_root)

            custom = root / "custom-data"
            layout2 = resolve_layout(repo_root=root / "app", env={**env, "BMT_DATA_DIR": str(custom)})
            self.assertEqual(layout2.data_root, custom.resolve())


class RegistryTests(unittest.TestCase):
    def test_registry_survives_runtime_replacement(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            data = root / "userdata"
            work = root / "work" / "LondonWorldSpace_AC4EA662"
            work.mkdir(parents=True)

            old_runtime = root / "runtime-v1"
            new_runtime = root / "runtime-v2"
            lay1 = resolve_layout(repo_root=old_runtime, data_root=data)
            reg = WorkspaceRegistry(lay1.registry_path)
            reg.record(work, project_id="pid-42", logical_mod_key="LondonWorldSpace", game="fallout4")

            # Simulate replacing the runtime: new runtime root, same user data root.
            lay2 = resolve_layout(repo_root=new_runtime, data_root=data)
            self.assertEqual(lay1.registry_path, lay2.registry_path)
            reg2 = WorkspaceRegistry(lay2.registry_path)
            found = reg2.find(logical_mod_key="london")
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["project_id"], "pid-42")
            # Re-recording updates in place instead of duplicating.
            reg2.record(work, project_id="pid-42", logical_mod_key="LondonWorldSpace", game="fallout4")
            self.assertEqual(len(reg2.list()), 1)


class GroupingTests(unittest.TestCase):
    def test_parse_suffix(self) -> None:
        self.assertEqual(parse_suffixed_name("LondonWorldSpace_AC4EA662"), ("LondonWorldSpace", "AC4EA662"))
        self.assertIsNone(parse_suffixed_name("LondonWorldSpace"))

    def test_groups_plain_and_suffixed_copies_and_flags_choice(self) -> None:
        cands = [
            {"work_dir": "/w/LondonWorldSpace", "logical_mod_key": "LondonWorldSpace", "project_id": "p1", "stage": "in_progress", "game": "fallout4", "compatible": True},
            {"work_dir": "/w/LondonWorldSpace_AC4EA662", "logical_mod_key": "LondonWorldSpace", "project_id": "p2", "stage": "in_progress", "game": "fallout4", "compatible": True},
            {"work_dir": "/w/OtherMod", "logical_mod_key": "OtherMod", "project_id": "p3", "stage": "prepared", "game": "skyrim", "compatible": True},
        ]
        groups = group_work_candidates(cands)
        london = next(g for g in groups if g["logical_mod_key"] == "londonworldspace")
        self.assertEqual(london["count"], 2)
        self.assertTrue(london["needs_choice"])
        self.assertTrue(london["has_suffixed_copy"])
        self.assertEqual(Path(london["canonical_work_dir"]).name, "LondonWorldSpace")
        other = next(g for g in groups if g["logical_mod_key"] == "othermod")
        self.assertFalse(other["needs_choice"])

    def test_discover_grouped_reads_real_manifests(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            parent = Path(td) / "work"
            _make_work(parent / "LondonWorldSpace", key="LondonWorldSpace", project_id="p1")
            _make_work(parent / "LondonWorldSpace_AC4EA662", key="LondonWorldSpace", project_id="p2")
            groups = discover_grouped(parent)
            london = next(g for g in groups if g["logical_mod_key"] == "londonworldspace")
            self.assertEqual(london["count"], 2)
            self.assertTrue(london["needs_choice"])
            # inspect_project must still resolve the same project ids.
            ids = {c["project_id"] for c in london["candidates"]}
            self.assertEqual(ids, {"p1", "p2"})


class UpgradeContinuityTests(unittest.TestCase):
    def test_upgrade_reinstall_keeps_project_id_and_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home, cwd, mods = root / "home", root / "proj", root / "mods"
            cwd.mkdir(parents=True)
            mods.mkdir()
            work = root / "work" / "LondonWorldSpace_AC4EA662"
            _make_work(work, key="LondonWorldSpace", project_id="pid-continuity")
            before = _hash_tree(work)

            spec = get_client_spec("opencode")
            paths = spec.resolve_paths(home=home, cwd=cwd, env={"HOME": str(home), "USERPROFILE": str(home)})
            install_skill_bundle(REPO_ROOT, Path(paths["skill_dir"]),
                                 engine_command=["python", str(REPO_ROOT / "bethesda_translate.py")])
            update_jsonc_mcp(Path(paths["config_path"]), server_name=spec.server_name,
                             command_argv=["python", str(REPO_ROOT / "bethesda_translate.py"), "mcp", "--stdio"],
                             schema_mode=spec.mcp_schema)

            res = run_upgrade(
                REPO_ROOT, agents=["opencode"], verify_stdio=False,
                home=home, cwd=cwd, env={"HOME": str(home), "USERPROFILE": str(home)},
                backup_root=root / "bak",
            )
            self.assertTrue(res["ok"], res)

            info = inspect_project(work, game="fallout4")
            self.assertTrue(info["compatible"], info.get("stop_reason"))
            self.assertEqual(info["project_id"], "pid-continuity")
            self.assertEqual(_hash_tree(work), before)


if __name__ == "__main__":
    unittest.main()
