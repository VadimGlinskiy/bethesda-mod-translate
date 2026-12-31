"""Environment-independent runtime discovery for Python 3.10+ and portable EXE (SET-02)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MIN_PYTHON = (3, 10)
_VER_RE = re.compile(r"Python\s+(\d+)\.(\d+)(?:\.(\d+))?")


@dataclass(frozen=True)
class RuntimeInfo:
    status: str  # ready | missing | broken
    kind: str  # exe | python | none
    command: tuple[str, ...] = ()
    executable: str = ""
    version: str = ""
    engine_root: str = ""
    reason: str = ""
    candidates: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "kind": self.kind,
            "command": list(self.command),
            "executable": self.executable,
            "version": self.version,
            "engine_root": self.engine_root,
            "reason": self.reason,
            "candidates": list(self.candidates),
        }


def _is_windows_store_stub(path_str: str) -> bool:
    low = path_str.replace("/", "\\").lower()
    return "\\microsoft\\windowsapps\\" in low and low.endswith(("python.exe", "python3.exe"))


def _probe_python(argv_prefix: list[str], *, timeout: float = 5.0) -> dict[str, Any]:
    exe = argv_prefix[0]
    if _is_windows_store_stub(exe):
        return {"ok": False, "executable": exe, "reason": "windows_store_stub"}
    try:
        proc = subprocess.run(
            [*argv_prefix, "-c", "import sys; print(sys.executable); print(f'{sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]}')"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            shell=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "executable": exe, "reason": f"exec_failed:{type(exc).__name__}"}
    if proc.returncode != 0:
        return {"ok": False, "executable": exe, "reason": f"exit_code_{proc.returncode}"}
    lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    if len(lines) < 2:
        return {"ok": False, "executable": exe, "reason": "unexpected_probe_output"}
    real_exe, ver = lines[0], lines[1]
    if _is_windows_store_stub(real_exe):
        return {"ok": False, "executable": real_exe, "reason": "windows_store_stub"}
    parts = ver.split(".")
    try:
        major, minor = int(parts[0]), int(parts[1])
    except (IndexError, ValueError):
        return {"ok": False, "executable": real_exe, "reason": f"bad_version:{ver}"}
    if (major, minor) < MIN_PYTHON:
        return {"ok": False, "executable": real_exe, "version": ver, "reason": f"python_too_old:{ver}"}
    return {"ok": True, "executable": real_exe, "version": ver, "kind": "python"}


def _probe_exe(exe_path: Path, *, timeout: float = 5.0) -> dict[str, Any]:
    if not exe_path.is_file():
        return {"ok": False, "executable": str(exe_path), "reason": "not_found"}
    try:
        proc = subprocess.run(
            [str(exe_path), "--list-games"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            shell=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "executable": str(exe_path), "reason": f"exec_failed:{type(exc).__name__}"}
    if proc.returncode != 0 or '"games"' not in (proc.stdout or ""):
        return {"ok": False, "executable": str(exe_path), "reason": f"invalid_exe_exit_{proc.returncode}"}
    return {"ok": True, "executable": str(exe_path), "version": "portable-exe", "kind": "exe"}


def discover_runtime(
    repo_root: Path,
    *,
    explicit_path: Path | str | None = None,
    prefer_exe: bool = True,
    env: dict[str, str] | None = None,
    timeout: float = 5.0,
) -> RuntimeInfo:
    """Discover a verified portable EXE or Python 3.10+ runtime without relying on PATH."""
    root = Path(repo_root).resolve()
    entry_py = root / "bethesda_translate.py"
    environ = os.environ if env is None else env
    path_env = environ.get("PATH", "")
    candidates: list[dict[str, Any]] = []

    # 1. Explicit override path
    if explicit_path:
        p = Path(explicit_path)
        if p.suffix.lower() == ".exe":
            res = _probe_exe(p, timeout=timeout)
            candidates.append(res)
            if res["ok"]:
                return RuntimeInfo(
                    status="ready",
                    kind="exe",
                    command=(str(p.resolve()),),
                    executable=str(p.resolve()),
                    version=res["version"],
                    engine_root=str(root),
                    reason="explicit_exe",
                    candidates=tuple(candidates),
                )
        else:
            res = _probe_python([str(p)], timeout=timeout)
            candidates.append(res)
            if res["ok"] and entry_py.is_file():
                return RuntimeInfo(
                    status="ready",
                    kind="python",
                    command=(res["executable"], str(entry_py)),
                    executable=res["executable"],
                    version=res["version"],
                    engine_root=str(root),
                    reason="explicit_python",
                    candidates=tuple(candidates),
                )
        return RuntimeInfo(
            status="broken",
            kind="none",
            engine_root=str(root),
            reason=str(res.get("reason") or "explicit_path_invalid"),
            candidates=tuple(candidates),
        )

    # 2. Portable EXE inside repo dist/ or adjacent to frozen binary
    if prefer_exe:
        exe_candidates = [root / "dist" / "bethesda-translate" / "bethesda-translate.exe"]
        if getattr(sys, "frozen", False):
            exe_candidates.insert(0, Path(sys.executable).resolve())
        seen_exe: set[str] = set()
        for exe in exe_candidates:
            key = str(exe).lower()
            if key in seen_exe:
                continue
            seen_exe.add(key)
            if exe.is_file():
                res = _probe_exe(exe, timeout=timeout)
                candidates.append(res)
                if res["ok"]:
                    return RuntimeInfo(
                        status="ready",
                        kind="exe",
                        command=(str(exe.resolve()),),
                        executable=str(exe.resolve()),
                        version=res["version"],
                        engine_root=str(root),
                        reason="portable_exe",
                        candidates=tuple(candidates),
                    )

    # 3. Python interpreters (current interpreter first, then PATH, then Windows py launcher)
    if entry_py.is_file():
        py_prefixes: list[list[str]] = []
        if not getattr(sys, "frozen", False) and sys.executable:
            py_prefixes.append([sys.executable])
        if path_env:
            for name in ("python", "python3"):
                found = shutil.which(name, path=path_env)
                if found:
                    py_prefixes.append([found])
            if os.name == "nt":
                py_launcher = shutil.which("py", path=path_env)
                if py_launcher:
                    py_prefixes.append([py_launcher, "-3"])
        elif os.name == "nt":
            for fallback in (
                Path(r"C:\Windows\py.exe"),
                Path(r"C:\Program Files\Python312\python.exe"),
                Path(r"C:\Program Files\Python311\python.exe"),
                Path(r"C:\Program Files\Python310\python.exe"),
            ):
                if fallback.is_file():
                    py_prefixes.append([str(fallback), "-3"] if fallback.name.lower() == "py.exe" else [str(fallback)])

        seen_py: set[str] = set()
        for prefix in py_prefixes:
            key = " ".join(prefix).lower()
            if key in seen_py:
                continue
            seen_py.add(key)
            res = _probe_python(prefix, timeout=timeout)
            candidates.append(res)
            if res["ok"]:
                return RuntimeInfo(
                    status="ready",
                    kind="python",
                    command=(res["executable"], str(entry_py)),
                    executable=res["executable"],
                    version=res["version"],
                    engine_root=str(root),
                    reason="verified_python",
                    candidates=tuple(candidates),
                )

    return RuntimeInfo(
        status="missing",
        kind="none",
        engine_root=str(root),
        reason="no_compatible_runtime_found_install_python_3_10_or_use_portable_exe",
        candidates=tuple(candidates),
    )
