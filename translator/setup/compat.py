"""Compatibility matrix validation and per-client release checks.

Read-only. The checker never edits a client config; release/CI runs it against
isolated copies or the real read-only profile. Every report names the client,
the version under test, and the first failed step so a schema drift or a
missing required tool is attributable.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

try:
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]

from translator.setup.config_editor import _entry_argv, strip_jsonc_comments
from translator.setup.probe import REQUIRED_MCP_TOOLS
from translator.setup.registry import LEGACY_SERVER_NAMES, get_client_spec

MATRIX_PATH = Path(__file__).resolve().parents[2] / "packaging" / "compatibility_matrix.json"

# Where the owned MCP entry is expected for each config schema.
def _container_for_schema(data: dict[str, Any], schema: str) -> tuple[dict[str, Any] | None, str]:
    if schema == "vscode_servers":
        c = data.get("servers")
        return (c if isinstance(c, dict) else None), "servers"
    if schema in ("opencode_v1", "opencode_auto"):
        mcp = data.get("mcp")
        if isinstance(mcp, dict) and isinstance(mcp.get("servers"), dict):
            return mcp["servers"], "mcp.servers"
        if isinstance(mcp, dict):
            return mcp, "mcp"
        return None, "mcp"
    if schema == "opencode_v2":
        mcp = data.get("mcp")
        servers = mcp.get("servers") if isinstance(mcp, dict) else None
        return (servers if isinstance(servers, dict) else None), "mcp.servers"
    # mcpServers JSON clients (claude/gemini/qwen/antigravity/kiro/copilot)
    c = data.get("mcpServers")
    return (c if isinstance(c, dict) else None), "mcpServers"


def load_matrix(path: Path | str | None = None) -> dict[str, Any]:
    p = Path(path) if path else MATRIX_PATH
    return json.loads(p.read_text(encoding="utf-8"))


def validate_matrix(matrix: dict[str, Any] | None = None) -> list[str]:
    """Return a list of structural problems (empty list = valid)."""
    matrix = matrix or load_matrix()
    problems: list[str] = []
    clients = matrix.get("clients")
    if not isinstance(clients, dict) or not clients:
        return ["matrix.clients missing or empty"]
    for cid, entry in clients.items():
        if not isinstance(entry, dict):
            problems.append(f"{cid}: entry must be an object")
            continue
        versions = entry.get("versions")
        if not isinstance(versions, list) or not versions:
            problems.append(f"{cid}: versions must be a non-empty list")
        else:
            for i, v in enumerate(versions):
                for field in ("line", "last_good_version", "status", "install_method"):
                    if not isinstance(v, dict) or not v.get(field):
                        problems.append(f"{cid}.versions[{i}] missing {field}")
        if not entry.get("recovery"):
            problems.append(f"{cid}: recovery text required")
    # OpenCode must track both supported configuration lines separately.
    oc = clients.get("opencode", {})
    lines = {v.get("line") for v in oc.get("versions", []) if isinstance(v, dict)}
    if not any(str(x).startswith("1") for x in lines) or not any(str(x).startswith("2") for x in lines):
        problems.append("opencode: matrix must contain separate 1.x and 2.x rows")
    return problems


def _parse_config(path: Path, config_format: str) -> tuple[dict[str, Any] | None, str | None]:
    if not path.is_file():
        return None, "config file not found"
    text = path.read_text(encoding="utf-8", errors="replace")
    if config_format == "toml":
        if tomllib is None:
            return None, "tomllib unavailable"
        try:
            return tomllib.loads(text), None
        except Exception as exc:  # noqa: BLE001
            return None, f"invalid TOML: {exc}"
    try:
        return json.loads(strip_jsonc_comments(text)), None
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON/JSONC: {exc}"


def check_config_schema(client_id: str, config_path: Path | str) -> dict[str, Any]:
    """Step 1: the config parses and the expected MCP container is the right type."""
    spec = get_client_spec(client_id)
    path = Path(config_path)
    data, parse_err = _parse_config(path, spec.config_format)
    if parse_err:
        return {"step": "config_schema", "status": "fail", "detail": parse_err, "expected_schema": spec.mcp_schema}
    assert data is not None
    if spec.config_format == "toml":
        servers = data.get("mcp_servers")
        if not isinstance(servers, dict):
            return {"step": "config_schema", "status": "fail", "detail": "TOML has no [mcp_servers.*] table", "expected_schema": "mcp_servers_toml"}
        return {"step": "config_schema", "status": "pass", "detail": "mcp_servers table present"}
    container, key_name = _container_for_schema(data, spec.mcp_schema)
    if container is None:
        # Distinguish "wrong key after a schema change" from "empty config".
        top_keys = sorted(data.keys())
        wrong = ""
        if spec.mcp_schema == "vscode_servers" and isinstance(data.get("mcpServers"), dict):
            wrong = "found mcpServers (Copilot harness) but VS Code classic expects top-level servers"
        elif spec.mcp_schema in ("mcp_servers_json", "copilot_json") and isinstance(data.get("servers"), dict):
            wrong = "found servers (VS Code format) but this client expects mcpServers"
        elif spec.mcp_schema.startswith("opencode") and not isinstance(data.get("mcp"), dict):
            wrong = f"mcp section changed shape: top-level keys={top_keys}"
        detail = wrong or f"expected '{key_name}' object; top-level keys={top_keys}"
        return {"step": "config_schema", "status": "fail", "detail": detail, "expected_schema": spec.mcp_schema}
    return {"step": "config_schema", "status": "pass", "detail": f"{key_name} object present"}


def _find_owned_entry(data: dict[str, Any], spec_schema: str, server_name: str) -> tuple[Any, str]:
    names = [server_name, *LEGACY_SERVER_NAMES]
    if spec_schema == "mcp_servers_toml":
        servers = data.get("mcp_servers") if isinstance(data, dict) else None
        if isinstance(servers, dict):
            for n in names:
                if n in servers:
                    return servers[n], n
        return None, ""
    container, _ = _container_for_schema(data or {}, spec_schema)
    if isinstance(container, dict):
        for n in names:
            if n in container:
                return container[n], n
    return None, ""


def check_registration_and_command(client_id: str, config_path: Path | str) -> list[dict[str, Any]]:
    """Steps 2-3: owned entry exists and its argv runs `mcp --stdio`."""
    spec = get_client_spec(client_id)
    path = Path(config_path)
    data, parse_err = _parse_config(path, spec.config_format)
    if parse_err or data is None:
        return [
            {"step": "mcp_registration", "status": "fail", "detail": parse_err or "no config"},
            {"step": "command_agreement", "status": "skip", "detail": "config unreadable"},
        ]
    entry, key = _find_owned_entry(data, spec.mcp_schema, spec.server_name)
    if entry is None:
        return [
            {"step": "mcp_registration", "status": "fail", "detail": f"no owned server key ({spec.server_name}/{LEGACY_SERVER_NAMES})"},
            {"step": "command_agreement", "status": "skip", "detail": "not registered"},
        ]
    reg = {"step": "mcp_registration", "status": "pass", "detail": f"owned key '{key}'"}
    argv = _entry_argv(entry)
    low = " ".join(argv).lower()
    agreed = "mcp" in argv and "--stdio" in argv and ("bethesda_translate" in low or "bethesda-translate" in low)
    cmd = {
        "step": "command_agreement",
        "status": "pass" if agreed else "fail",
        "detail": "argv runs mcp --stdio with the bethesda engine" if agreed else f"unexpected argv: {argv[:6]}",
    }
    return [reg, cmd]


def check_skill_discovery(skill_roots: list[Path]) -> dict[str, Any]:
    for root in skill_roots:
        if (Path(root) / "SKILL.md").is_file():
            return {"step": "skill_discovery", "status": "pass", "detail": str(root)}
    return {"step": "skill_discovery", "status": "fail", "detail": "no SKILL.md in any resolved skill root"}


def evaluate_tool_names(tool_names: set[str] | list[str] | None) -> dict[str, Any]:
    if tool_names is None:
        return {"step": "tool_list", "status": "skip", "detail": "no probe/tool list supplied"}
    names = {str(n) for n in tool_names}
    missing = sorted(REQUIRED_MCP_TOOLS - names)
    return {
        "step": "tool_list",
        "status": "pass" if not missing else "fail",
        "detail": "all required tools present" if not missing else f"missing required tools: {missing}",
        "missing": missing,
    }


def evaluate_client(
    client_id: str,
    *,
    version: str | None = None,
    home: Path | str | None = None,
    cwd: Path | str | None = None,
    env: dict[str, str] | None = None,
    config_path: Path | str | None = None,
    tool_names: set[str] | list[str] | None = None,
    probe: dict[str, Any] | None = None,
    matrix: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run the ordered release checklist for one client. Read-only."""
    spec = get_client_spec(client_id)
    matrix = matrix or load_matrix()
    m_entry = (matrix.get("clients") or {}).get(client_id, {})
    versions = m_entry.get("versions") or []
    version_label = version or (versions[0].get("last_good_version") if versions else "unknown")
    version_line = versions[0].get("line") if versions else ""

    h = Path(home) if home else Path.home()
    c = Path(cwd) if cwd else Path.cwd()
    paths = spec.resolve_paths(home=h, cwd=c, env=env)
    cfg = Path(config_path) if config_path else Path(paths["config_path"])

    checks: list[dict[str, Any]] = []
    checks.append({
        "step": "matrix_entry",
        "status": "pass" if versions else "fail",
        "detail": f"{version_line} {version_label}".strip(),
    })
    checks.append(check_config_schema(client_id, cfg))
    checks.extend(check_registration_and_command(client_id, cfg))
    checks.append(check_skill_discovery([Path(p) for p in paths.get("skill_roots", [paths["skill_dir"]])]))

    if probe is not None:
        missing = probe.get("missing_required_tools") or []
        checks.append({
            "step": "tool_list",
            "status": "pass" if not missing else "fail",
            "detail": "probe required tools present" if not missing else f"probe missing: {missing}",
            "missing": list(missing),
        })
        checks.append({
            "step": "reconnect",
            "status": "pass" if probe.get("ok") else "fail",
            "detail": str(probe.get("status") or probe.get("error") or ""),
        })
    else:
        checks.append(evaluate_tool_names(tool_names))
        checks.append({"step": "reconnect", "status": "skip", "detail": "no live probe in offline check"})

    failed = next((c for c in checks if c["status"] == "fail"), None)
    return {
        "client": client_id,
        "display_name": m_entry.get("display_name", spec.display_name),
        "version": version_label,
        "version_line": version_line,
        "os": "windows-x64",
        "compatible": failed is None,
        "failed_step": failed["step"] if failed else None,
        "failure_detail": failed["detail"] if failed else "",
        "checks": checks,
        "recovery": m_entry.get("recovery", "Run setup --repair for this client and restart it."),
        "config_path": str(cfg),
    }
