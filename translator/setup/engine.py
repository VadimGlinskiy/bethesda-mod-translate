"""Unified setup and read-only doctor orchestration (SET-06, SET-09)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from translator.setup.bdd_check import check_all_bdds
from translator.setup.bundle import install_skill_bundle, verify_skill_bundle
from translator.setup.config_editor import (
    BackupTransaction, json_server_entry, toml_server_block, update_jsonc_mcp, update_toml_mcp,
)
from translator.setup.probe import probe_mcp_stdio
from translator.setup.registry import (
    detect_clients,
    get_client_spec,
    installed_skill_dirs,
    select_skill_install_dir,
)
from translator.setup.runtime import discover_runtime


def _build_mcp_argv(runtime_command: list[str], allowed_roots: list[str]) -> list[str]:
    argv = [*runtime_command, "mcp", "--stdio"]
    for root in allowed_roots:
        r = str(root).strip()
        if r:
            argv.extend(["--allowed-root", str(Path(r).resolve())])
    return argv


def _resolve_target_clients(
    *,
    agents: list[str] | None,
    all_installed: bool,
    home: Path | None,
    cwd: Path | None,
    env: dict[str, str] | None,
) -> tuple[list[str], dict[str, Any]]:
    det = detect_clients(home=home, cwd=cwd, env=env)
    if agents:
        return [get_client_spec(a).client_id for a in agents], det
    if all_installed:
        return [c["id"] for c in det["clients"] if c["state"] == "installed"], det
    if det["current_client"]:
        return [det["current_client"]], det
    installed = [c["id"] for c in det["clients"] if c["state"] == "installed"]
    if len(installed) == 1:
        return installed, det
    return [], det


def _manual_configs(cid: str, argv: list[str]) -> dict[str, Any]:
    """Return isolated fragments, never the user's config or its secrets."""
    spec = get_client_spec(cid)
    if spec.config_format == "toml":
        return {"toml": toml_server_block(spec.server_name, argv[0], argv[1:])}
    if cid == "opencode":
        servers = {spec.server_name: json_server_entry("opencode_v2", argv)}
        return {"v1": {"mcp": servers}, "v2": {"mcp": {"servers": servers}}}
    key = "servers" if spec.mcp_schema == "vscode_servers" else "mcpServers"
    return {"json": {key: {spec.server_name: json_server_entry(spec.mcp_schema, argv)}}}


def run_setup(
    repo_root: Path,
    *,
    profiles: dict[str, Any],
    agents: list[str] | None = None,
    all_installed: bool = False,
    allowed_roots: list[str] | None = None,
    dry_run: bool = False,
    verify_stdio: bool = True,
    skill_only: bool = False,
    explicit_runtime: str | None = None,
    home: Path | None = None,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    backup_root: Path | str | None = None,
) -> dict[str, Any]:
    """Install skill bundle, register MCP server, back up configs, and probe stdio."""
    root = Path(repo_root).resolve()
    environ = os.environ if env is None else env
    h = Path(home) if home is not None else Path(environ.get("HOME") or environ.get("USERPROFILE") or Path.home())
    c = Path(cwd) if cwd is not None else Path.cwd()

    targets, det = _resolve_target_clients(agents=agents, all_installed=all_installed, home=h, cwd=c, env=environ)
    if not targets:
        return {
            "ok": False,
            "status": "selection_required",
            "error": {"code": "client_ambiguous", "message": "Specify --agent <id> or --all to choose target client(s)."},
            "detection": det,
        }

    runtime = discover_runtime(root, explicit_path=explicit_runtime, env=environ)
    if runtime.status != "ready":
        return {
            "ok": False,
            "status": "broken",
            "error": {"code": "runtime_missing", "message": runtime.reason},
            "runtime": runtime.to_dict(),
        }

    eff_roots = [str(Path(r).resolve()) for r in (allowed_roots or []) if str(r).strip()]
    if not eff_roots:
        # Never open the entire disk; default safely to repo's work/ directory.
        eff_roots = [str((root / "work").resolve())]

    mcp_argv = _build_mcp_argv(list(runtime.command), eff_roots)
    backups_dir = Path(backup_root) if backup_root else root / "work" / ".setup_backups"
    results: dict[str, Any] = {}
    all_ok = True

    for cid in targets:
        spec = get_client_spec(cid)
        paths = spec.resolve_paths(home=h, cwd=c, env=environ)
        cfg_path = paths["config_path"]
        # Upgrade an already-detected copy in place instead of creating a duplicate
        # in the client's default root (FIX-02).
        skill_dir = select_skill_install_dir(paths)

        if skill_only:
            bundle = install_skill_bundle(root, skill_dir, engine_command=list(runtime.command), dry_run=dry_run)
            ok = bundle["ok"]
            all_ok = all_ok and ok
            results[cid] = {
                "ok": ok, "status": ("dry_run" if dry_run else "skill_installed") if ok else "broken",
                "config_path": str(cfg_path), "skill_dir": str(skill_dir), "bundle": bundle,
                "mcp_argv": mcp_argv, "mcp_configs": _manual_configs(cid, mcp_argv),
                "next_step": "Конфиг MCP не изменён. Добавьте только запись BMT, затем проверьте bmt_engine_info в чате." if ok else str(bundle.get("error")),
            }
            continue

        tx = BackupTransaction(backups_dir, client=cid)
        if not dry_run:
            tx.snapshot_file(cfg_path)

        bundle_res = install_skill_bundle(root, skill_dir, engine_command=list(runtime.command), dry_run=dry_run)
        if not bundle_res["ok"]:
            all_ok = False
            tx.record_step("install_skill_bundle", False, str(bundle_res.get("error")))
            if not dry_run:
                tx.persist_manifest()
            results[cid] = {"ok": False, "status": "broken", "bundle": bundle_res}
            continue
        tx.record_step("install_skill_bundle", True, str(skill_dir))

        if spec.config_format == "toml":
            cfg_res = update_toml_mcp(
                cfg_path,
                server_name=spec.server_name,
                command=mcp_argv[0],
                args=mcp_argv[1:],
                dry_run=dry_run,
            )
        else:
            cfg_res = update_jsonc_mcp(
                cfg_path,
                server_name=spec.server_name,
                command_argv=mcp_argv,
                schema_mode=spec.mcp_schema,
                dry_run=dry_run,
            )

        if not cfg_res["ok"]:
            all_ok = False
            tx.record_step("register_mcp", False, str(cfg_res.get("error")))
            rb = tx.rollback() if not dry_run else None
            if not dry_run:
                tx.persist_manifest()
            results[cid] = {"ok": False, "status": "broken", "bundle": bundle_res, "config": cfg_res, "rollback": rb}
            continue
        tx.record_step("register_mcp", True, str(cfg_path))

        probe_res = None
        if verify_stdio and not dry_run:
            probe_res = probe_mcp_stdio(mcp_argv)
            tx.record_step("probe_mcp_stdio", bool(probe_res["ok"]), str(probe_res.get("status")))
            if not probe_res["ok"]:
                all_ok = False

        if not dry_run:
            tx.persist_manifest()

        status = (
            "dry_run" if dry_run
            else "restart_required" if (probe_res is None or probe_res["ok"])
            else "broken"
        )
        results[cid] = {
            "ok": cfg_res["ok"] and bundle_res["ok"] and (probe_res is None or probe_res["ok"]),
            "status": status,
            "config_path": str(cfg_path),
            "skill_dir": str(skill_dir),
            "allowed_roots": eff_roots,
            "bundle": bundle_res,
            "config": cfg_res,
            "probe": probe_res,
            "next_step": spec.reload_hint if status == "restart_required" else "",
        }

    return {
        "ok": all_ok,
        "dry_run": dry_run,
        "runtime": runtime.to_dict(),
        "clients": results,
        "bdd": check_all_bdds(profiles),
    }


def run_doctor(
    repo_root: Path,
    *,
    profiles: dict[str, Any],
    agent: str | None = None,
    verify_stdio: bool = True,
    explicit_runtime: str | None = None,
    home: Path | None = None,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Read-only diagnostics separating skill, runtime, registration, server, client, and BDD states."""
    root = Path(repo_root).resolve()
    environ = os.environ if env is None else env
    h = Path(home) if home is not None else Path(environ.get("HOME") or environ.get("USERPROFILE") or Path.home())
    c = Path(cwd) if cwd is not None else Path.cwd()

    runtime = discover_runtime(root, explicit_path=explicit_runtime, env=environ)
    det = detect_clients(home=h, cwd=c, env=environ)
    bdds = check_all_bdds(profiles)
    from translator.plugin_project import plugin_core_doctor

    plugin_core = plugin_core_doctor(environ.get("BETHESDA_PLUGIN_CORE_EXE") or None)

    client_reports: dict[str, Any] = {}
    targets = [get_client_spec(agent).client_id] if agent else [x["id"] for x in det["clients"]]

    for cid in targets:
        spec = get_client_spec(cid)
        paths = spec.resolve_paths(home=h, cwd=c, env=environ)
        installed_dirs = installed_skill_dirs(paths)
        verify_dir = installed_dirs[0] if installed_dirs else paths["skill_dir"]
        bundle_info = verify_skill_bundle(verify_dir)
        cfg_exists = paths["config_path"].is_file()
        registered = False
        if cfg_exists:
            raw = paths["config_path"].read_text(encoding="utf-8", errors="replace").lower()
            registered = ("bethesda_mod_translate" in raw) or ("bethesda-mod-translate" in raw)

        if bundle_info["status"] == "not_installed" and not registered:
            overall = "not_installed"
        elif bundle_info["status"] == "ready" and not registered:
            overall = "skill_installed"
        elif registered and bundle_info["status"] != "ready":
            overall = "broken"
        elif registered and runtime.status != "ready":
            overall = "broken"
        elif registered:
            overall = "mcp_registered"
        else:
            overall = "broken"

        client_reports[cid] = {
            "status": overall,
            "config_path": str(paths["config_path"]),
            "config_exists": cfg_exists,
            "mcp_registered": registered,
            "skill": bundle_info,
            "skill_installed_dirs": [str(p) for p in installed_dirs],
            "client_connected": "unknown",  # external process cannot confirm active chat tools
            "session_verified": "unknown",
        }

    probe_res = None
    if verify_stdio and runtime.status == "ready":
        probe_res = probe_mcp_stdio(_build_mcp_argv(list(runtime.command), [str((root / "work").resolve())]))

    from translator.setup.paths_registry import inspect_shared_paths

    return {
        "ok": runtime.status == "ready" and (probe_res is None or bool(probe_res["ok"])),
        "runtime": runtime.to_dict(),
        "server_probe": probe_res,
        "plugin_core": plugin_core,
        "clients": client_reports,
        "bdd": bdds,
        "shared_paths": inspect_shared_paths(),
        "note": "An external doctor process cannot confirm tool visibility inside an active agent chat; call bmt_engine_info in-session to verify.",
    }
