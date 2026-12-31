"""Client registry and environment detection for P0 agents (SET-03, SET-07, SET-08)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LEGACY_SERVER_NAMES: tuple[str, ...] = ("bethesda_mod_translate", "bethesda-mod-translate")
SKILL_DIR_NAME = "bethesda-mod-translate"


def installed_skill_dirs(paths: dict[str, Any]) -> list[Path]:
    """All candidate skill roots that currently contain SKILL.md (FIX-02).

    OpenCode scans several global roots (native ``~/.config/opencode/skills`` and
    compatibility ``~/.claude/skills`` / ``~/.agents/skills``), so checking only the
    native default produced false ``skill=False`` for a shared ``~/.agents`` install.
    """
    roots = paths.get("skill_roots") or [paths.get("skill_dir")]
    found: list[Path] = []
    for raw in roots:
        if raw is None:
            continue
        candidate = Path(raw)
        if (candidate / "SKILL.md").is_file():
            found.append(candidate)
    return found


def installed_skill_dir(paths: dict[str, Any]) -> Path | None:
    """First existing skill install, in candidate priority order."""
    dirs = installed_skill_dirs(paths)
    return dirs[0] if dirs else None


def select_skill_install_dir(paths: dict[str, Any]) -> Path:
    """Upgrade an existing install in place; otherwise use the client's default root.

    Avoids creating a second copy of the same skill in another scanned directory.
    """
    return installed_skill_dir(paths) or Path(paths["skill_dir"])


@dataclass(frozen=True)
class ClientSpec:
    client_id: str
    display_name: str
    config_format: str  # jsonc | json | toml
    server_name: str
    reload_hint: str
    env_hints: tuple[str, ...]
    mcp_schema: str  # opencode_auto | mcp_servers_toml | mcp_servers_json
    supports_skill: bool = True

    def resolve_paths(self, *, home: Path, cwd: Path, env: dict[str, str] | None = None) -> dict[str, Path]:
        environ = os.environ if env is None else env
        if self.client_id == "opencode":
            xdg = Path(environ.get("XDG_CONFIG_HOME") or (home / ".config"))
            oc_config_dir = xdg / "opencode"
            global_jsonc = oc_config_dir / "opencode.jsonc"
            global_json = oc_config_dir / "opencode.json"
            proj_jsonc = cwd / "opencode.jsonc"
            proj_json = cwd / "opencode.json"
            cfg = (
                proj_jsonc if proj_jsonc.is_file()
                else proj_json if proj_json.is_file()
                else global_jsonc if global_jsonc.is_file()
                else global_json
            )
            # OpenCode scans native config skills plus Claude/Agents compatibility
            # roots (global and project). Project roots are checked at cwd only;
            # full upward walk is left to the client (FIX-02).
            native_skill_dir = oc_config_dir / "skills" / SKILL_DIR_NAME
            skill_roots = [
                home / ".claude" / "skills" / SKILL_DIR_NAME,
                home / ".agents" / "skills" / SKILL_DIR_NAME,
                native_skill_dir,
                oc_config_dir / "skill" / SKILL_DIR_NAME,
                cwd / ".opencode" / "skills" / SKILL_DIR_NAME,
                cwd / ".agents" / "skills" / SKILL_DIR_NAME,
                cwd / ".claude" / "skills" / SKILL_DIR_NAME,
            ]
            return {
                "marker_dir": oc_config_dir,
                "config_path": cfg,
                "skill_dir": native_skill_dir,
                "skill_roots": skill_roots,
            }
        if self.client_id == "codex":
            codex_home = Path(environ.get("CODEX_HOME") or (home / ".codex"))
            skill_dir = home / ".agents" / "skills" / SKILL_DIR_NAME
            return {
                "marker_dir": codex_home,
                "config_path": codex_home / "config.toml",
                "skill_dir": skill_dir,
                "skill_roots": [skill_dir],
            }
        if self.client_id == "claude-code":
            claude_home = Path(environ.get("CLAUDE_CONFIG_DIR") or (home / ".claude"))
            skill_dir = claude_home / "skills" / SKILL_DIR_NAME
            return {
                "marker_dir": claude_home,
                "config_path": home / ".claude.json",
                "skill_dir": skill_dir,
                "skill_roots": [skill_dir],
            }
        if self.client_id == "gemini-cli":
            gemini_home = Path(environ.get("GEMINI_CLI_HOME") or (home / ".gemini"))
            skill_dir = gemini_home / "skills" / SKILL_DIR_NAME
            return {
                "marker_dir": gemini_home,
                "config_path": gemini_home / "settings.json",
                "skill_dir": skill_dir,
                "skill_roots": [skill_dir],
            }
        if self.client_id == "antigravity":
            # SET-18: official global MCP config is ~/.gemini/config/mcp_config.json.
            gemini_cfg = home / ".gemini" / "config"
            native_skill = gemini_cfg / "skills" / SKILL_DIR_NAME
            return {
                "marker_dir": gemini_cfg,
                "config_path": gemini_cfg / "mcp_config.json",
                "skill_dir": native_skill,
                "skill_roots": [
                    native_skill,
                    home / ".agents" / "skills" / SKILL_DIR_NAME,
                    home / ".gemini" / "antigravity" / "skills" / SKILL_DIR_NAME,
                ],
            }
        if self.client_id == "qwen-code":
            qwen_home = Path(environ.get("QWEN_HOME") or (home / ".qwen"))
            skill_dir = qwen_home / "skills" / SKILL_DIR_NAME
            return {
                "marker_dir": qwen_home,
                "config_path": qwen_home / "settings.json",
                "skill_dir": skill_dir,
                "skill_roots": [skill_dir, home / ".agents" / "skills" / SKILL_DIR_NAME],
            }
        if self.client_id == "vscode":
            # Classic VS Code user MCP file uses a top-level "servers" map (SET-18).
            appdata = Path(environ.get("APPDATA") or (home / "AppData" / "Roaming"))
            code_user = appdata / "Code" / "User"
            shared_skill = home / ".agents" / "skills" / SKILL_DIR_NAME
            return {
                "marker_dir": code_user,
                "config_path": code_user / "mcp.json",
                "skill_dir": shared_skill,
                "skill_roots": [
                    shared_skill,
                    home / ".copilot" / "skills" / SKILL_DIR_NAME,
                    home / ".claude" / "skills" / SKILL_DIR_NAME,
                ],
            }
        if self.client_id == "copilot-cli":
            copilot_home = Path(environ.get("COPILOT_HOME") or (home / ".copilot"))
            skill_dir = copilot_home / "skills" / SKILL_DIR_NAME
            return {
                "marker_dir": copilot_home,
                "config_path": copilot_home / "mcp-config.json",
                "skill_dir": skill_dir,
                "skill_roots": [skill_dir, home / ".agents" / "skills" / SKILL_DIR_NAME],
            }
        if self.client_id == "kiro":
            kiro_home = Path(environ.get("KIRO_HOME") or (home / ".kiro"))
            skill_dir = kiro_home / "skills" / SKILL_DIR_NAME
            return {
                "marker_dir": kiro_home,
                "config_path": kiro_home / "settings" / "mcp.json",
                "skill_dir": skill_dir,
                "skill_roots": [skill_dir, home / ".agents" / "skills" / SKILL_DIR_NAME],
            }
        raise ValueError(f"Unknown client_id: {self.client_id}")


CLIENT_REGISTRY: dict[str, ClientSpec] = {
    "opencode": ClientSpec(
        client_id="opencode",
        display_name="OpenCode (1.x / 2.x)",
        config_format="jsonc",
        server_name="bethesda-mod-translate",
        reload_hint="Перезапустите OpenCode, чтобы загрузились инструменты MCP.",
        env_hints=("OPENCODE", "OPENCODE_PID", "OPENCODE_CONFIG"),
        mcp_schema="opencode_auto",
    ),
    "codex": ClientSpec(
        client_id="codex",
        display_name="OpenAI Codex",
        config_format="toml",
        server_name="bethesda_mod_translate",
        reload_hint="Перезапустите Codex, чтобы активировались инструменты bmt_*.",
        env_hints=("CODEX_HOME", "CODEX_SANDBOX", "CODEX_THREAD_ID"),
        mcp_schema="mcp_servers_toml",
    ),
    "claude-code": ClientSpec(
        client_id="claude-code",
        display_name="Claude Code",
        config_format="json",
        server_name="bethesda-mod-translate",
        reload_hint="Перезапустите Claude Code (или выполните /mcp), чтобы подключить сервер.",
        env_hints=("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"),
        mcp_schema="mcp_servers_json",
    ),
    "gemini-cli": ClientSpec(
        client_id="gemini-cli",
        display_name="Gemini CLI",
        config_format="json",
        server_name="bethesda-mod-translate",
        reload_hint="Перезапустите Gemini CLI (или выполните /mcp refresh), чтобы подключить сервер.",
        env_hints=("GEMINI_CLI", "GEMINI_CLI_HOME"),
        mcp_schema="mcp_servers_json",
    ),
    "antigravity": ClientSpec(
        client_id="antigravity",
        display_name="Google Antigravity",
        config_format="json",
        server_name="bethesda-mod-translate",
        reload_hint="В Antigravity откройте /mcp и перезапустите сервер (или перезапустите IDE); глобальный конфиг доверенный.",
        env_hints=(),
        mcp_schema="mcp_servers_json",
    ),
    "qwen-code": ClientSpec(
        client_id="qwen-code",
        display_name="Qwen Code CLI",
        config_format="json",
        server_name="bethesda-mod-translate",
        reload_hint="Перезапустите Qwen Code или выполните /mcp; в недоверенной папке MCP отключается — одобрите сервер (qwen mcp approve).",
        env_hints=("QWEN_HOME",),
        mcp_schema="mcp_servers_json",
    ),
    "vscode": ClientSpec(
        client_id="vscode",
        display_name="Visual Studio Code (MCP)",
        config_format="json",
        server_name="bethesda-mod-translate",
        reload_hint="В VS Code выполните «MCP: List Servers» и перезапустите bethesda-mod-translate; в Restricted Mode серверы не запускаются — доверьте папку.",
        env_hints=("TERM_PROGRAM",),
        mcp_schema="vscode_servers",
    ),
    "copilot-cli": ClientSpec(
        client_id="copilot-cli",
        display_name="GitHub Copilot CLI",
        config_format="json",
        server_name="bethesda-mod-translate",
        reload_hint="Перезапустите сессию Copilot CLI или используйте /mcp; проектные .mcp.json требуют доверия папки.",
        env_hints=("COPILOT_HOME",),
        mcp_schema="copilot_json",
    ),
    "kiro": ClientSpec(
        client_id="kiro",
        display_name="Kiro",
        config_format="json",
        server_name="bethesda-mod-translate",
        reload_hint="Включите MCP в настройках Kiro; сохранение mcp.json переподключает серверы автоматически.",
        env_hints=("KIRO_HOME",),
        mcp_schema="mcp_servers_json",
    ),
}


def get_client_spec(client_id: str) -> ClientSpec:
    key = client_id.strip().lower().replace("_", "-")
    aliases = {
        "claude": "claude-code",
        "gemini": "gemini-cli",
        "qwen": "qwen-code",
        "copilot": "copilot-cli",
        "github-copilot": "copilot-cli",
        "code": "vscode",
        "vs-code": "vscode",
    }
    key = aliases.get(key, key)
    if key not in CLIENT_REGISTRY:
        valid = ", ".join(sorted(CLIENT_REGISTRY.keys()))
        raise ValueError(f"Unknown client '{client_id}'. Supported: {valid}")
    return CLIENT_REGISTRY[key]


def _default_home(env: dict[str, str] | None = None) -> Path:
    environ = os.environ if env is None else env
    for k in ("HOME", "USERPROFILE"):
        if environ.get(k):
            return Path(environ[k])
    return Path.home()


def detect_clients(
    *,
    home: Path | None = None,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Read-only detection of current, installed, and stale client profiles."""
    environ = os.environ if env is None else env
    h = Path(home) if home is not None else _default_home(environ)
    c = Path(cwd) if cwd is not None else Path.cwd()

    current_candidates: list[str] = []
    rows: list[dict[str, Any]] = []
    for cid, spec in CLIENT_REGISTRY.items():
        paths = spec.resolve_paths(home=h, cwd=c, env=environ)
        marker_exists = paths["marker_dir"].exists()
        config_exists = paths["config_path"].is_file()
        installed_roots = installed_skill_dirs(paths)
        skill_exists = bool(installed_roots)
        is_current_hint = any(environ.get(k) for k in spec.env_hints)
        if is_current_hint:
            current_candidates.append(cid)
        if config_exists:
            state = "installed"
        elif marker_exists:
            state = "stale_or_unconfigured"
        else:
            state = "absent"
        rows.append({
            "id": cid,
            "name": spec.display_name,
            "state": state,
            "config_format": spec.config_format,
            "config_path": str(paths["config_path"]),
            "config_exists": config_exists,
            "skill_dir": str(paths["skill_dir"]),
            "skill_roots": [str(p) for p in paths.get("skill_roots") or [paths["skill_dir"]]],
            "skill_installed": skill_exists,
            "skill_installed_dir": str(installed_roots[0]) if installed_roots else "",
            "skill_installed_dirs": [str(p) for p in installed_roots],
            "marker_exists": marker_exists,
            "current_hint": is_current_hint,
        })

    return {
        "home": str(h),
        "cwd": str(c),
        "current_client": current_candidates[0] if len(current_candidates) == 1 else None,
        "ambiguous_current": current_candidates if len(current_candidates) > 1 else [],
        "clients": rows,
    }


def list_clients(**kwargs: Any) -> list[dict[str, Any]]:
    return detect_clients(**kwargs)["clients"]
