"""Repair, safe upgrade and removal of installed clients/skills (SET-15).

All operations are:
- previewable (``dry_run`` returns the planned actions without writes);
- backed up for config files via BackupTransaction;
- conservative about user data: work/, BDD, glossaries, logs and decisions are
  never touched, and a shared skill directory is removed only when no remaining
  registered client still resolves to it.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import uuid
from pathlib import Path
from typing import Any

try:
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]

from translator.setup.bundle import (
    install_skill_bundle,
    read_skill_version,
    verify_skill_bundle,
)
from translator.setup.config_editor import (
    BackupTransaction,
    _entry_argv,
    remove_jsonc_mcp,
    remove_toml_mcp,
    strip_jsonc_comments,
    update_jsonc_mcp,
    update_toml_mcp,
)
from translator.setup.engine import _build_mcp_argv, _resolve_target_clients
from translator.setup.probe import probe_mcp_stdio
from translator.setup.registry import (
    LEGACY_SERVER_NAMES,
    SKILL_DIR_NAME,
    ClientSpec,
    detect_clients,
    get_client_spec,
    installed_skill_dirs,
    select_skill_install_dir,
)
from translator.setup.runtime import discover_runtime

_OWNED_MARKER = "engine.json"


def _names(spec: ClientSpec) -> list[str]:
    out: list[str] = []
    for n in (spec.server_name, *LEGACY_SERVER_NAMES):
        if n not in out:
            out.append(n)
    return out


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _owned_skill_dir(path: Path) -> bool:
    """True only for an installer-managed bethesda skill folder (engine.json marker)."""
    p = Path(path)
    if not p.is_dir() or p.name != SKILL_DIR_NAME:
        return False
    if p.parent.name not in ("skills", "skill"):
        return False
    marker = p / _OWNED_MARKER
    if not marker.is_file():
        return False
    try:
        meta = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(meta, dict) and meta.get("name") == "bethesda-mod-translate"


def _read_existing_argv(path: Path, names: list[str]) -> list[str] | None:
    """Return the stored MCP argv for an owned entry, or None (SET-15 root preservation)."""
    p = Path(path)
    if not p.is_file():
        return None
    text = p.read_text(encoding="utf-8", errors="replace")
    try:
        data = json.loads(strip_jsonc_comments(text)) if text.strip() else {}
        containers: list[dict[str, Any]] = []
        mcp = data.get("mcp")
        if isinstance(mcp, dict):
            containers.append(mcp)
            servers = mcp.get("servers")
            if isinstance(servers, dict):
                containers.append(servers)
        if isinstance(data.get("mcpServers"), dict):
            containers.append(data["mcpServers"])
        for container in containers:
            for name in names:
                if name in container:
                    return _entry_argv(container[name])
    except (ValueError, TypeError):
        pass
    if tomllib is not None:
        try:
            parsed = tomllib.loads(text)
            servers = parsed.get("mcp_servers")
            if isinstance(servers, dict):
                for name in names:
                    if name in servers:
                        return _entry_argv(servers[name])
        except (ValueError, OSError):
            pass
    return None


def _count_own_entries(path: Path, names: list[str]) -> int:
    """Count current + legacy owned server keys across JSON/JSONC/TOML config."""
    p = Path(path)
    if not p.is_file():
        return 0
    text = p.read_text(encoding="utf-8", errors="replace")
    wanted = set(names)
    count = 0
    try:
        data = json.loads(strip_jsonc_comments(text)) if text.strip() else {}
        if isinstance(data, dict):
            mcp_servers = data.get("mcpServers")
            if isinstance(mcp_servers, dict):
                count += sum(1 for k in mcp_servers if k in wanted)
            mcp = data.get("mcp")
            if isinstance(mcp, dict):
                count += sum(1 for k in mcp if k in wanted)
                nested = mcp.get("servers")
                if isinstance(nested, dict):
                    count += sum(1 for k in nested if k in wanted)
    except (ValueError, TypeError):
        pass
    if tomllib is not None:
        try:
            parsed = tomllib.loads(text)
            servers = parsed.get("mcp_servers")
            if isinstance(servers, dict):
                count += sum(1 for k in servers if k in wanted)
        except (ValueError, OSError):
            pass
    return count


def _detect_opencode_schema(path: Path) -> str:
    p = Path(path)
    if p.is_file():
        try:
            data = json.loads(strip_jsonc_comments(p.read_text(encoding="utf-8")))
            mcp = data.get("mcp")
            if isinstance(mcp, dict):
                if isinstance(mcp.get("servers"), dict):
                    return "opencode_v2"
                if any(
                    isinstance(v, dict) and ("command" in v or v.get("type") == "local")
                    for v in mcp.values()
                ):
                    return "opencode_v1"
        except (ValueError, OSError):
            pass
    return "opencode_auto"


def _preserve_suffix_argv(
    runtime_command: tuple[str, ...] | list[str],
    existing_argv: list[str] | None,
    allowed_roots: list[str],
) -> list[str]:
    """Replace only the engine prefix; keep `mcp --stdio ... --allowed-root ...` flags."""
    if existing_argv and "mcp" in existing_argv:
        idx = existing_argv.index("mcp")
        suffix = existing_argv[idx:]
        if "--stdio" not in suffix:
            suffix = [*suffix, "--stdio"]
        return [*list(runtime_command), *suffix]
    return _build_mcp_argv(list(runtime_command), allowed_roots)


def _apply_config(
    spec: ClientSpec,
    config_path: Path,
    argv: list[str],
    *,
    dry_run: bool,
    schema_mode: str | None = None,
) -> dict[str, Any]:
    names = _names(spec)
    if spec.config_format == "toml":
        removed = remove_toml_mcp(config_path, server_names=names, dry_run=dry_run)
        if not removed.get("ok"):
            return removed
        return update_toml_mcp(
            config_path,
            server_name=spec.server_name,
            command=argv[0],
            args=argv[1:],
            dry_run=dry_run,
        )
    removed = remove_jsonc_mcp(config_path, server_names=names, dry_run=dry_run)
    if not removed.get("ok"):
        return removed
    mode = schema_mode or spec.mcp_schema
    if spec.client_id == "opencode" and mode == "opencode_auto":
        mode = _detect_opencode_schema(config_path)
    return update_jsonc_mcp(
        config_path,
        server_name=spec.server_name,
        command_argv=argv,
        schema_mode=mode,
        dry_run=dry_run,
    )


def _resolve_common(
    repo_root: Path,
    *,
    agents: list[str] | None,
    all_installed: bool,
    home: Path | None,
    cwd: Path | None,
    env: dict[str, str] | None,
    explicit_runtime: str | None,
):
    import os

    root = Path(repo_root).resolve()
    environ = os.environ if env is None else env
    h = Path(home) if home is not None else Path(environ.get("HOME") or environ.get("USERPROFILE") or Path.home())
    c = Path(cwd) if cwd is not None else Path.cwd()
    det = detect_clients(home=h, cwd=c, env=environ)
    targets, _ = _resolve_target_clients(
        agents=agents, all_installed=all_installed, home=h, cwd=c, env=environ
    )
    runtime = discover_runtime(root, explicit_path=explicit_runtime, env=environ)
    return root, h, c, environ, det, targets, runtime


def _selection_required(det: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "selection_required",
        "error": {"code": "client_ambiguous", "message": "Specify --agent <id> or --all."},
        "detection": det,
        "clients": {},
    }


def run_repair(
    repo_root: Path,
    *,
    profiles: dict[str, Any] | None = None,
    agents: list[str] | None = None,
    all_installed: bool = False,
    allowed_roots: list[str] | None = None,
    dry_run: bool = False,
    verify_stdio: bool = False,
    explicit_runtime: str | None = None,
    home: Path | None = None,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    backup_root: Path | None = None,
) -> dict[str, Any]:
    """Fix only detected drift: moved engine path, incomplete bundle, duplicate entries."""
    root, h, c, environ, det, targets, runtime = _resolve_common(
        repo_root, agents=agents, all_installed=all_installed, home=home, cwd=cwd, env=env,
        explicit_runtime=explicit_runtime,
    )
    if not targets:
        return _selection_required(det)
    if runtime.status != "ready":
        return {"ok": False, "status": "broken", "error": {"code": "runtime_missing", "message": runtime.reason}, "runtime": runtime.to_dict(), "clients": {}}

    eff_roots = [str(Path(r).resolve()) for r in (allowed_roots or []) if str(r).strip()] or [str((root / "work").resolve())]
    backups = Path(backup_root) if backup_root else root / "work" / ".setup_backups"
    results: dict[str, Any] = {}
    all_ok = True

    for cid in targets:
        spec = get_client_spec(cid)
        paths = spec.resolve_paths(home=h, cwd=c, env=environ)
        cfg = Path(paths["config_path"])
        actions: list[dict[str, Any]] = []
        tx = BackupTransaction(backups, client=f"repair-{cid}")
        if not dry_run:
            tx.snapshot_file(cfg)

        names = _names(spec)
        existing_argv = _read_existing_argv(cfg, names)
        argv = _preserve_suffix_argv(runtime.command, existing_argv, eff_roots)
        own_count = _count_own_entries(cfg, names)
        argv_drift = existing_argv is None or [str(x) for x in existing_argv] != [str(x) for x in argv]
        if own_count <= 1 and not argv_drift:
            cfg_res: dict[str, Any] = {"ok": True, "changed": False, "noop": True}
        else:
            schema_mode = _detect_opencode_schema(cfg) if spec.client_id == "opencode" else None
            cfg_res = _apply_config(spec, cfg, argv, dry_run=dry_run, schema_mode=schema_mode)
        cfg_changed = bool(cfg_res.get("changed"))
        actions.append({
            "action": "config_dedupe_and_register",
            "changed": cfg_changed,
            "own_entries": own_count,
            "argv_drift": argv_drift,
            "result": cfg_res,
        })
        if not cfg_res.get("ok"):
            all_ok = False

        target_skill = select_skill_install_dir(paths)
        before = verify_skill_bundle(target_skill)
        skill_action = "none"
        if before.get("status") != "ready":
            skill_action = "reinstall_bundle"
            if not dry_run:
                inst = install_skill_bundle(root, target_skill, engine_command=list(runtime.command))
                if not inst.get("ok"):
                    all_ok = False
                    skill_action = "install_failed"
            actions.append({"action": "skill_bundle_repair", "changed": True, "status_before": before.get("status"), "target": str(target_skill)})
        else:
            actions.append({"action": "skill_bundle_ok", "changed": False, "target": str(target_skill)})

        # Clean interrupted upgrade staging dirs for this skill.
        stale = sorted(target_skill.parent.glob(f".{SKILL_DIR_NAME}.new-*"))
        for st in stale:
            if dry_run:
                actions.append({"action": "remove_stale_staging", "changed": True, "target": str(st)})
            else:
                shutil.rmtree(st, ignore_errors=True)
                actions.append({"action": "remove_stale_staging", "changed": True, "target": str(st)})

        probe_res = None
        if verify_stdio and not dry_run and runtime.status == "ready":
            probe_res = probe_mcp_stdio(_build_mcp_argv(list(runtime.command), eff_roots))
            if not probe_res.get("ok"):
                all_ok = False

        if not dry_run:
            tx.record_step("repair", all_ok, cid)
            tx.persist_manifest()

        results[cid] = {
            "status": "dry_run" if dry_run else ("repaired" if all_ok else "broken"),
            "config_path": str(cfg),
            "skill_dir": str(target_skill),
            "skill_status_before": before.get("status"),
            "actions": actions,
            "probe": probe_res,
            "backup": str(tx.dir),
        }

    return {"ok": all_ok, "dry_run": dry_run, "operation": "repair", "runtime": runtime.to_dict(), "clients": results}


def _in_use_skill_dirs(det: dict[str, Any], *, exclude_client: str) -> set[Path]:
    """Skill roots of clients that remain registered after removing exclude_client."""
    in_use: set[Path] = set()
    for row in det.get("clients", []):
        cid = row["id"]
        if cid == exclude_client:
            continue
        if not row.get("config_exists"):
            continue
        cfg_text = ""
        try:
            cfg_text = Path(row["config_path"]).read_text(encoding="utf-8", errors="replace").lower()
        except OSError:
            continue
        if "bethesda" not in cfg_text:
            continue
        spec = get_client_spec(cid)
        # Re-resolve with the same home/cwd encoded in the row paths is unnecessary:
        # the detection row already lists every candidate root.
        for raw in row.get("skill_roots") or ([row["skill_dir"]] if row.get("skill_dir") else []):
            in_use.add(Path(raw).resolve())
    return in_use


def run_remove(
    repo_root: Path,
    *,
    agents: list[str] | None = None,
    all_installed: bool = False,
    dry_run: bool = False,
    home: Path | None = None,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    backup_root: Path | None = None,
) -> dict[str, Any]:
    """Remove only installer-owned config sections and skill copies (SET-15)."""
    root, h, c, environ, det, targets, runtime = _resolve_common(
        repo_root, agents=agents, all_installed=all_installed, home=home, cwd=cwd, env=env,
        explicit_runtime=None,
    )
    if not targets:
        return _selection_required(det)

    backups = Path(backup_root) if backup_root else root / "work" / ".setup_backups"
    results: dict[str, Any] = {}
    all_ok = True

    for cid in targets:
        spec = get_client_spec(cid)
        paths = spec.resolve_paths(home=h, cwd=c, env=environ)
        cfg = Path(paths["config_path"])
        tx = BackupTransaction(backups, client=f"remove-{cid}")
        if not dry_run:
            tx.snapshot_file(cfg)

        # Config removal (not upsert): call the format-specific remover directly.
        names = _names(spec)
        if spec.config_format == "toml":
            cfg_res = remove_toml_mcp(cfg, server_names=names, dry_run=dry_run)
        else:
            cfg_res = remove_jsonc_mcp(cfg, server_names=names, dry_run=dry_run)
        if not cfg_res.get("ok"):
            all_ok = False

        candidates = list(dict.fromkeys([*paths.get("skill_roots", []), paths["skill_dir"]]))
        owned = [Path(d) for d in candidates if _owned_skill_dir(Path(d))]
        in_use = _in_use_skill_dirs(det, exclude_client=cid)

        removed_skills: list[str] = []
        kept_shared: list[dict[str, str]] = []
        for d in owned:
            if d.resolve() in in_use:
                kept_shared.append({"path": str(d), "reason": "still referenced by another registered client"})
                continue
            if dry_run:
                removed_skills.append(str(d))
                continue
            dest = tx.dir / "removed_skills" / f"{d.parent.name}__{d.name}"
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.move(str(d), str(dest))
                removed_skills.append(str(d))
            except OSError as exc:
                all_ok = False
                kept_shared.append({"path": str(d), "reason": f"remove_failed:{exc}"})

        if not dry_run:
            tx.record_step("remove", all_ok, cid)
            tx.persist_manifest()

        results[cid] = {
            "status": "dry_run" if dry_run else ("removed" if all_ok else "broken"),
            "config_path": str(cfg),
            "config_removal": cfg_res,
            "removed_skill_dirs": removed_skills,
            "kept_shared_skill_dirs": kept_shared,
            "backup": str(tx.dir),
        }

    return {"ok": all_ok, "dry_run": dry_run, "operation": "remove", "clients": results}


def _verify_candidate_integrity(candidate: Path) -> dict[str, Any]:
    """Optional version.json sha256 manifest check for an upgrade candidate (SET-15)."""
    vj = candidate / "version.json"
    if not vj.is_file():
        return {"ok": True, "checked": False}
    try:
        meta = json.loads(vj.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": {"code": "bad_version_json", "message": str(exc)}}
    files = meta.get("files")
    if not isinstance(files, dict):
        return {"ok": True, "checked": False, "version": meta.get("version")}
    for rel, want in files.items():
        f = candidate / str(rel)
        if not f.is_file():
            return {"ok": False, "error": {"code": "candidate_missing_file", "message": rel}}
        got = _sha256_file(f)
        if got.lower() != str(want).lower():
            return {"ok": False, "error": {"code": "sha256_mismatch", "message": f"{rel}: expected {want}, got {got}"}}
    return {"ok": True, "checked": True, "version": meta.get("version")}


def run_upgrade(
    repo_root: Path,
    *,
    profiles: dict[str, Any] | None = None,
    agents: list[str] | None = None,
    all_installed: bool = False,
    candidate: str | None = None,
    allowed_roots: list[str] | None = None,
    dry_run: bool = False,
    verify_stdio: bool = False,
    explicit_runtime: str | None = None,
    home: Path | None = None,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    backup_root: Path | None = None,
    _post_switch_hook: Any | None = None,
) -> dict[str, Any]:
    """Stage a new bundle, switch atomically-ish, and roll back on any failure (SET-15)."""
    root, h, c, environ, det, targets, runtime = _resolve_common(
        repo_root, agents=agents, all_installed=all_installed, home=home, cwd=cwd, env=env,
        explicit_runtime=explicit_runtime,
    )
    if not targets:
        return _selection_required(det)
    if runtime.status != "ready":
        return {"ok": False, "status": "broken", "error": {"code": "runtime_missing", "message": runtime.reason}, "clients": {}}

    source = Path(candidate).resolve() if candidate else root
    integrity = _verify_candidate_integrity(source)
    if not integrity.get("ok"):
        return {"ok": False, "status": "broken", "error": integrity["error"], "clients": {}}
    source_verify = verify_skill_bundle(source)
    if source_verify.get("status") != "ready":
        return {"ok": False, "status": "broken", "error": {"code": "bundle_source_incomplete", "message": str(source_verify.get("missing_files"))}, "clients": {}}

    eff_roots = [str(Path(r).resolve()) for r in (allowed_roots or []) if str(r).strip()] or [str((root / "work").resolve())]
    backups = Path(backup_root) if backup_root else root / "work" / ".setup_backups"
    results: dict[str, Any] = {}
    all_ok = True

    for cid in targets:
        spec = get_client_spec(cid)
        paths = spec.resolve_paths(home=h, cwd=c, env=environ)
        cfg = Path(paths["config_path"])
        target = select_skill_install_dir(paths)
        parent = target.parent
        parent.mkdir(parents=True, exist_ok=True)
        source_version = read_skill_version(source)
        current_version = read_skill_version(target)

        stale = sorted(parent.glob(f".{SKILL_DIR_NAME}.new-*"))
        for st in stale:
            shutil.rmtree(st, ignore_errors=True)

        stage = parent / f".{SKILL_DIR_NAME}.new-{uuid.uuid4().hex[:8]}"
        prev_dir = backups / f"upgrade-{cid}-{uuid.uuid4().hex[:8]}" / "prev-skill"
        actions: list[dict[str, Any]] = [
            {"action": "version", "from": current_version, "to": source_version},
        ]

        if dry_run:
            actions.append({"action": "stage_and_switch", "changed": True, "target": str(target), "stage": str(stage)})
            results[cid] = {"status": "dry_run", "config_path": str(cfg), "skill_dir": str(target), "actions": actions}
            continue

        inst = install_skill_bundle(source, stage, engine_command=list(runtime.command))
        if not inst.get("ok"):
            shutil.rmtree(stage, ignore_errors=True)
            all_ok = False
            results[cid] = {"status": "broken", "config_path": str(cfg), "skill_dir": str(target), "actions": actions + [{"action": "stage_failed", "detail": inst.get("error")}]}
            continue

        switched = False
        try:
            if target.exists():
                prev_dir.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(target), str(prev_dir))
            shutil.move(str(stage), str(target))
            switched = True

            post = verify_skill_bundle(target)
            if post.get("status") != "ready":
                raise RuntimeError(f"post-switch verification failed: {post.get('missing_files')}")

            existing_argv = _read_existing_argv(cfg, _names(spec))
            argv = _preserve_suffix_argv(runtime.command, existing_argv, eff_roots)
            schema_mode = _detect_opencode_schema(cfg) if spec.client_id == "opencode" else None
            cfg_res = _apply_config(spec, cfg, argv, dry_run=False, schema_mode=schema_mode)
            if not cfg_res.get("ok"):
                raise RuntimeError(f"config update failed: {cfg_res.get('error')}")

            if _post_switch_hook is not None:
                _post_switch_hook(cid)

            probe_res = None
            if verify_stdio:
                probe_res = probe_mcp_stdio(_build_mcp_argv(list(runtime.command), eff_roots))
                if not probe_res.get("ok"):
                    raise RuntimeError("stdio probe failed after upgrade")

            actions.append({"action": "switched", "changed": True, "prev_backup": str(prev_dir)})
            results[cid] = {
                "status": "upgraded",
                "config_path": str(cfg),
                "skill_dir": str(target),
                "version_from": current_version,
                "version_to": source_version,
                "actions": actions,
                "probe": probe_res,
                "prev_backup": str(prev_dir),
            }
        except Exception as exc:  # rollback
            rolled_back = False
            try:
                if target.exists():
                    shutil.rmtree(target, ignore_errors=True)
                if prev_dir.exists():
                    shutil.move(str(prev_dir), str(target))
                    rolled_back = True
            except OSError:
                rolled_back = False
            shutil.rmtree(stage, ignore_errors=True)
            all_ok = False
            actions.append({"action": "rollback", "ok": rolled_back, "error": f"{type(exc).__name__}: {exc}"})
            results[cid] = {
                "status": "rolled_back" if rolled_back else "broken",
                "config_path": str(cfg),
                "skill_dir": str(target),
                "actions": actions,
                "error": f"{type(exc).__name__}: {exc}",
            }

    return {"ok": all_ok, "dry_run": dry_run, "operation": "upgrade", "runtime": runtime.to_dict(), "clients": results}
