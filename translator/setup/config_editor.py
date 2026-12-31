"""Safe, comment-preserving JSON/JSONC/TOML config editors with atomic writes and backups (SET-04, SET-05)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from translator.setup.registry import LEGACY_SERVER_NAMES

try:
    import tomllib  # Python 3.11+
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _detect_newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def strip_jsonc_comments(text: str) -> str:
    """Strip // and /* */ comments and trailing commas from JSONC for validation/parsing."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_str = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in ("\r", "\n"):
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    cleaned = "".join(out)
    return re.sub(r",\s*([}\]])", r"\1", cleaned)


def _atomic_write_text(path: Path, text: str, *, expected_sha256: str | None = None) -> None:
    if expected_sha256 is not None:
        if not path.is_file():
            raise RuntimeError(f"Concurrent modification: {path} was deleted before write")
        current = _sha256_bytes(path.read_bytes())
        if current != expected_sha256:
            raise RuntimeError(f"Concurrent modification detected in {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise


def _safe_atomic_write(path: Path, text: str, expected_sha256: str | None) -> dict[str, Any] | None:
    """Atomic write that converts OS/permission failures into an error dict (SET-20)."""
    try:
        _atomic_write_text(path, text, expected_sha256=expected_sha256)
        return None
    except OSError as exc:
        return {
            "ok": False,
            "error": {"code": "write_failed", "message": f"{type(exc).__name__}: {exc}"},
            "path": str(path),
        }


def _is_owned_command(cmd: Any) -> bool:
    blob = " ".join(str(x) for x in cmd) if isinstance(cmd, list) else str(cmd or "")
    low = blob.lower()
    return any(tok in low for tok in ("bethesda_translate.py", "bethesda-translate.exe", "bethesda_translate"))


def _format_toml_value(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, list):
        return "[" + ", ".join(_format_toml_value(x) for x in val) + "]"
    s = str(val).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{s}"'


def _parse_toml_check(text: str) -> dict[str, Any] | None:
    if tomllib is None:
        return None
    return tomllib.loads(text)


def toml_server_block(server_name: str, command: str, args: list[str], nl: str = "\n") -> str:
    return nl.join([
        f"[mcp_servers.{server_name}]",
        f"command = {_format_toml_value(command)}",
        f"args = {_format_toml_value(args)}",
    ]) + nl


def json_server_entry(schema: str, argv: list[str]) -> dict[str, Any]:
    if schema in ("opencode_v1", "opencode_v2"):
        return {"type": "local", "command": list(argv)}
    entry = {"command": argv[0], "args": list(argv[1:])}
    if schema == "vscode_servers":
        return {"type": "stdio", **entry}
    if schema == "copilot_json":
        return {"type": "local", **entry, "tools": ["*"]}
    return entry


def update_toml_mcp(
    path: Path,
    *,
    server_name: str,
    command: str,
    args: list[str],
    dry_run: bool = False,
) -> dict[str, Any]:
    """Safely upsert [mcp_servers.<server_name>] in a TOML file preserving comments and other servers."""
    existed = path.is_file()
    raw_bytes = path.read_bytes() if existed else b""
    before_sha = _sha256_bytes(raw_bytes) if existed else None
    text = raw_bytes.decode("utf-8") if existed else ""
    nl = _detect_newline(text) if text else "\n"

    # Validate existing TOML before modifying anything
    if existed and text.strip():
        try:
            parsed = _parse_toml_check(text)
        except Exception as exc:
            return {"ok": False, "error": {"code": "corrupt_toml", "message": f"Invalid TOML in {path}: {exc}"}}
        if parsed is not None:
            servers = parsed.get("mcp_servers")
            if isinstance(servers, dict):
                for legacy in LEGACY_SERVER_NAMES:
                    if legacy in servers:
                        entry = servers[legacy]
                        cmd_check = [entry.get("command", ""), *(entry.get("args") or [])] if isinstance(entry, dict) else []
                        if not _is_owned_command(cmd_check):
                            return {
                                "ok": False,
                                "error": {
                                    "code": "server_name_conflict",
                                    "message": f"Existing '{legacy}' entry in {path} is not owned by bethesda-mod-translate.",
                                },
                            }

    new_block = toml_server_block(server_name, command, args, nl)

    # Match existing [mcp_servers.<name>] or legacy [mcp_servers.bethesda-mod-translate]
    header_re = re.compile(
        r"^\[mcp_servers\.(?:" + "|".join(re.escape(n) for n in (server_name, *LEGACY_SERVER_NAMES)) + r")\]\s*$",
        re.MULTILINE,
    )
    matches = list(header_re.finditer(text))
    if len(matches) > 1:
        return {
            "ok": False,
            "error": {"code": "duplicate_section", "message": f"Multiple bethesda MCP sections found in {path}"},
        }

    if matches:
        start = matches[0].start()
        next_hdr = re.search(r"^\[[^\]]+\]\s*$", text[matches[0].end():], re.MULTILINE)
        end = (matches[0].end() + next_hdr.start()) if next_hdr else len(text)
        prefix = text[:start]
        suffix = text[end:]
        updated = prefix + new_block + (nl + suffix.lstrip("\r\n") if suffix.strip() else suffix)
    else:
        sep = "" if (not text or text.endswith(("\n\n", "\r\n\r\n"))) else (nl if text.endswith(("\n", "\r\n")) else nl + nl)
        updated = text + sep + new_block

    # Validate result TOML before writing
    try:
        _parse_toml_check(updated)
    except Exception as exc:
        return {"ok": False, "error": {"code": "invalid_generated_toml", "message": f"Validation failed: {exc}"}}

    changed = (not existed) or (updated.encode("utf-8") != raw_bytes)
    if dry_run:
        return {"ok": True, "dry_run": True, "changed": changed, "path": str(path), "server_name": server_name}
    if changed:
        write_err = _safe_atomic_write(path, updated, before_sha)
        if write_err is not None:
            return write_err
    return {"ok": True, "dry_run": False, "changed": changed, "path": str(path), "server_name": server_name}


def update_jsonc_mcp(
    path: Path,
    *,
    server_name: str,
    command_argv: list[str],
    schema_mode: str = "mcp_servers_json",  # mcp_servers_json | opencode_auto | opencode_v1 | opencode_v2
    dry_run: bool = False,
) -> dict[str, Any]:
    """Safely upsert an MCP entry into JSON or JSONC config without dropping other servers."""
    existed = path.is_file()
    raw_bytes = path.read_bytes() if existed else b""
    before_sha = _sha256_bytes(raw_bytes) if existed else None
    text = raw_bytes.decode("utf-8") if existed else ""
    has_comments = existed and bool(re.search(r"(^|[^:])//|/\*", text, re.MULTILINE))
    nl = _detect_newline(text) if text else "\n"

    data: dict[str, Any] = {}
    if existed and text.strip():
        try:
            parsed = json.loads(strip_jsonc_comments(text))
        except json.JSONDecodeError as exc:
            return {"ok": False, "error": {"code": "corrupt_json", "message": f"Invalid JSON/JSONC in {path}: {exc}"}}
        if not isinstance(parsed, dict):
            return {"ok": False, "error": {"code": "invalid_root", "message": f"Config root must be an object: {path}"}}
        data = parsed

    if schema_mode == "opencode_auto":
        mcp_obj = data.get("mcp")
        if isinstance(mcp_obj, dict) and "servers" in mcp_obj and isinstance(mcp_obj["servers"], dict):
            effective_mode = "opencode_v2"
        elif isinstance(mcp_obj, dict) and any(
            isinstance(v, dict) and ("command" in v or v.get("type") == "local")
            for v in mcp_obj.values()
        ):
            effective_mode = "opencode_v1"
        else:
            effective_mode = "opencode_v2"
    else:
        effective_mode = schema_mode

    if effective_mode in ("opencode_v1", "opencode_v2"):
        mcp_block = data.setdefault("mcp", {})
        if not isinstance(mcp_block, dict):
            return {"ok": False, "error": {"code": "invalid_mcp_section", "message": f"'mcp' must be an object in {path}"}}
        container = mcp_block.setdefault("servers", {}) if effective_mode == "opencode_v2" else mcp_block
        if not isinstance(container, dict):
            return {"ok": False, "error": {"code": "invalid_mcp_section", "message": f"'mcp.servers' must be an object in {path}"}}
        new_entry = json_server_entry(effective_mode, command_argv)
        target_key = server_name
        for legacy in LEGACY_SERVER_NAMES:
            if legacy in container:
                existing_entry = container[legacy]
                if isinstance(existing_entry, dict) and not _is_owned_command(existing_entry.get("command")):
                    return {
                        "ok": False,
                        "error": {"code": "server_name_conflict", "message": f"Existing '{legacy}' is not owned by bethesda-mod-translate."},
                    }
                target_key = legacy
                break
        if container.get(target_key) == new_entry:
            return {"ok": True, "dry_run": dry_run, "changed": False, "path": str(path), "schema": effective_mode, "server_name": target_key}
        container[target_key] = new_entry
    else:
        # SET-18: JSON clients share mcpServers but differ in entry shape;
        # classic VS Code user mcp.json uses a top-level "servers" map.
        container = data.setdefault("servers" if effective_mode == "vscode_servers" else "mcpServers", {})
        new_entry = json_server_entry(effective_mode, command_argv)
        if not isinstance(container, dict):
            section = "servers" if effective_mode == "vscode_servers" else "mcpServers"
            return {"ok": False, "error": {"code": "invalid_mcp_section", "message": f"'{section}' must be an object in {path}"}}
        target_key = server_name
        for legacy in LEGACY_SERVER_NAMES:
            if legacy in container:
                existing_entry = container[legacy]
                if isinstance(existing_entry, dict) and not _is_owned_command(_entry_argv(existing_entry)):
                    return {
                        "ok": False,
                        "error": {"code": "server_name_conflict", "message": f"Existing '{legacy}' is not owned by bethesda-mod-translate."},
                    }
                target_key = legacy
                break
        if container.get(target_key) == new_entry:
            return {"ok": True, "dry_run": dry_run, "changed": False, "path": str(path), "schema": effective_mode, "server_name": target_key}
        container[target_key] = new_entry

    # Refuse to silently strip comments from an existing JSONC file when we must rewrite it.
    if has_comments:
        return {
            "ok": False,
            "error": {
                "code": "jsonc_comments_present",
                "message": f"{path} contains JSONC comments; automatic rewrite refused to avoid losing comments.",
            },
            "schema": effective_mode,
        }

    rendered = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if nl == "\r\n":
        rendered = rendered.replace("\n", "\r\n")
    changed = (not existed) or (rendered.encode("utf-8") != raw_bytes)

    if dry_run:
        return {"ok": True, "dry_run": True, "changed": changed, "path": str(path), "schema": effective_mode, "server_name": target_key}
    if changed:
        write_err = _safe_atomic_write(path, rendered, before_sha)
        if write_err is not None:
            return write_err
    return {"ok": True, "dry_run": False, "changed": changed, "path": str(path), "schema": effective_mode, "server_name": target_key}


def _entry_argv(entry: Any) -> list[str]:
    """Normalize a JSON/TOML MCP server entry to a full argv list (SET-15)."""
    if isinstance(entry, dict):
        cmd = entry.get("command")
        if isinstance(cmd, list):
            return [str(x) for x in cmd]
        argv = [str(cmd)] if cmd else []
        args = entry.get("args")
        if isinstance(args, list):
            argv.extend(str(x) for x in args)
        return argv
    if isinstance(entry, list):
        return [str(x) for x in entry]
    return []


def remove_jsonc_mcp(
    path: Path,
    *,
    server_names: list[str],
    dry_run: bool = False,
) -> dict[str, Any]:
    """Remove owned bethesda MCP entries (current + legacy names) from JSON/JSONC.

    Refuses to rewrite a JSONC file that contains comments, mirroring the
    upsert safety rule, because a generic JSON re-dump would drop them.
    """
    p = Path(path)
    if not p.is_file():
        return {"ok": True, "dry_run": dry_run, "changed": False, "path": str(p), "removed": []}
    raw = p.read_bytes()
    before_sha = _sha256_bytes(raw)
    text = raw.decode("utf-8")
    if re.search(r"(^|[^:])//|/\*", text, re.MULTILINE):
        return {
            "ok": False,
            "error": {"code": "jsonc_comments_present", "message": f"{p} contains JSONC comments; remove the server section manually to preserve them."},
        }
    try:
        data = json.loads(strip_jsonc_comments(text)) if text.strip() else {}
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": {"code": "corrupt_json", "message": f"Invalid JSON/JSONC in {p}: {exc}"}}
    if not isinstance(data, dict):
        return {"ok": False, "error": {"code": "invalid_root", "message": f"Config root must be an object: {p}"}}

    names = set(server_names)
    containers: list[dict[str, Any]] = []
    mcp = data.get("mcp")
    if isinstance(mcp, dict):
        containers.append(mcp)
        servers = mcp.get("servers")
        if isinstance(servers, dict):
            containers.append(servers)
    mcp_servers = data.get("mcpServers")
    if isinstance(mcp_servers, dict):
        containers.append(mcp_servers)

    removed: list[str] = []
    for container in containers:
        for name in list(container.keys()):
            if name not in names:
                continue
            argv = _entry_argv(container[name])
            if argv and not _is_owned_command(argv):
                return {
                    "ok": False,
                    "error": {"code": "server_name_conflict", "message": f"Refusing to remove non-owned '{name}' from {p}."},
                }
            container.pop(name, None)
            removed.append(name)

    changed = bool(removed)
    if dry_run or not changed:
        return {"ok": True, "dry_run": dry_run, "changed": changed, "path": str(p), "removed": sorted(set(removed))}
    rendered = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    nl = _detect_newline(text)
    if nl == "\r\n":
        rendered = rendered.replace("\n", "\r\n")
    write_err = _safe_atomic_write(p, rendered, before_sha)
    if write_err is not None:
        return write_err
    return {"ok": True, "dry_run": False, "changed": True, "path": str(p), "removed": sorted(set(removed))}


def remove_toml_mcp(
    path: Path,
    *,
    server_names: list[str],
    dry_run: bool = False,
) -> dict[str, Any]:
    """Remove owned [mcp_servers.<name>] sections (current + legacy) from TOML."""
    p = Path(path)
    if not p.is_file():
        return {"ok": True, "dry_run": dry_run, "changed": False, "path": str(p), "removed": []}
    raw = p.read_bytes()
    before_sha = _sha256_bytes(raw)
    text = raw.decode("utf-8")
    nl = _detect_newline(text)

    removed: list[str] = []
    updated = text
    for name in server_names:
        header_re = re.compile(r"^\[mcp_servers\." + re.escape(name) + r"\]\s*$", re.MULTILINE)
        match = header_re.search(updated)
        if not match:
            continue
        next_header = re.search(r"^\[[^\]]+\]\s*$", updated[match.end():], re.MULTILINE)
        end = match.end() + next_header.start() if next_header else len(updated)
        block = updated[match.start():end]
        if "bethesda" not in block.lower():
            return {
                "ok": False,
                "error": {"code": "server_name_conflict", "message": f"Refusing to remove non-owned [mcp_servers.{name}] from {p}."},
            }
        # Also swallow the newline immediately before the removed header to avoid blank gaps.
        start = match.start()
        if start > 0 and updated[start - 1] == "\n":
            start -= 1
            if start > 0 and updated[start - 1] == "\r":
                start -= 1
        updated = updated[:start] + updated[end:]
        removed.append(name)

    if not removed:
        return {"ok": True, "dry_run": dry_run, "changed": False, "path": str(p), "removed": []}

    if tomllib is not None:
        try:
            tomllib.loads(updated)
        except Exception as exc:
            return {"ok": False, "error": {"code": "invalid_generated_toml", "message": f"Removal would produce invalid TOML: {exc}"}}

    if dry_run:
        return {"ok": True, "dry_run": True, "changed": True, "path": str(p), "removed": removed}
    write_err = _safe_atomic_write(p, updated, before_sha)
    if write_err is not None:
        return write_err
    return {"ok": True, "dry_run": False, "changed": True, "path": str(p), "removed": removed}


class BackupTransaction:
    """Reversible file backup journal bound to one setup operation (SET-05)."""

    def __init__(self, backup_root: Path, *, client: str, op_id: str | None = None) -> None:
        self.op_id = op_id or f"setup_{client}_{uuid.uuid4().hex[:10]}"
        self.client = client
        self.dir = Path(backup_root) / self.op_id
        self.saved_files: list[dict[str, Any]] = []
        self.created_paths: list[str] = []
        self.steps: list[dict[str, Any]] = []

    def record_step(self, step: str, ok: bool, detail: str = "") -> None:
        self.steps.append({
            "step": step,
            "ok": ok,
            "detail": detail,
            "at": datetime.now(timezone.utc).isoformat(),
        })

    def snapshot_file(self, path: Path) -> None:
        p = Path(path).resolve()
        self.dir.mkdir(parents=True, exist_ok=True)
        if p.is_file():
            raw = p.read_bytes()
            idx = len(self.saved_files)
            bak = self.dir / f"file_{idx}.bak"
            bak.write_bytes(raw)
            self.saved_files.append({
                "path": str(p),
                "backup_file": str(bak),
                "sha256": _sha256_bytes(raw),
            })
        else:
            self.created_paths.append(str(p))

    def persist_manifest(self) -> Path:
        self.dir.mkdir(parents=True, exist_ok=True)
        manifest_path = self.dir / "manifest.json"
        manifest = {
            "op_id": self.op_id,
            "client": self.client,
            "saved_files": self.saved_files,
            "created_paths": self.created_paths,
            "steps": self.steps,
        }
        _atomic_write_text(manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        return manifest_path

    def rollback(self) -> dict[str, Any]:
        restored: list[str] = []
        removed: list[str] = []
        errors: list[str] = []
        for entry in reversed(self.saved_files):
            dst = Path(entry["path"])
            bak = Path(entry["backup_file"])
            try:
                if bak.is_file():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(bak, dst)
                    restored.append(str(dst))
            except OSError as exc:
                errors.append(f"restore_failed:{dst}:{exc}")
        for raw_path in reversed(self.created_paths):
            p = Path(raw_path)
            try:
                if p.is_file():
                    p.unlink()
                    removed.append(str(p))
            except OSError as exc:
                errors.append(f"remove_failed:{p}:{exc}")
        return {"ok": not errors, "op_id": self.op_id, "restored": restored, "removed": removed, "errors": errors}
