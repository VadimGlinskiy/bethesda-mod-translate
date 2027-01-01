"""SET-17: build a versioned, self-contained Windows portable package.

Run with the interpreter that has PyInstaller (the project uses Python 3.12):

    py -3.12 scripts/build_portable.py [--version 1.0.0] [--with-sqlite] [--skip-bdd]

Outputs (all build output is git-ignored under release/ and dist/):
  release/BethesdaModTranslate-<ver>/...            assembled package
  release/BethesdaModTranslate-<ver>.zip            versioned archive
  release/SHA256SUMS.txt                            archive checksum
  reports/set17_portable_build.json                 machine-readable report

The packaged EXE is rebuilt from the current source via build/bethesda-translate.spec.
Only the six BDD *.xml.gz archives are shipped by default; built bdd.sqlite files
are optional (--with-sqlite) because they are large and derived. BDD are third-party
localization data (1C-SoftClub/Akella/Bethesda) — see packaging/REDISTRIBUTION.md.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "bethesda-translate"
PKG_NAME = "BethesdaModTranslate"

ASSET_DIRS = ["games", "references", "docs", "contracts"]
ASSET_FILES = ["SKILL.md", "INSTALL.md", "README.md", "LICENSE"]
SKILL_FILES = [
    "SKILL.md", "INSTALL.md",
    "references/skyrim.md", "references/fallout4.md", "references/fallout3.md",
    "references/vegas.md", "references/oblivion.md", "references/morrowind.md",
    "docs/MCP_SETUP.md", "docs/CLIENTS.md", "docs/INSTALL_LAYOUT.md",
    "docs/install/README.md", "docs/PLUGIN_WORKFLOW.md", "contracts/mcp_tools.md",
]


def log(msg: str) -> None:
    print(f"[set17] {msg}", flush=True)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_version() -> str:
    skill = ROOT / "SKILL.md"
    for line in skill.read_text(encoding="utf-8").splitlines()[:8]:
        if line.strip().lower().startswith("version:"):
            return line.split(":", 1)[1].strip().strip('"').strip("'")
    return "0.0.0"


def run_pyinstaller(dist_root: Path) -> Path:
    spec = ROOT / "build" / f"{APP_NAME}.spec"
    if not spec.is_file():
        raise SystemExit(f"spec not found: {spec}")
    log("building EXE with PyInstaller ...")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            str(spec),
            "--noconfirm",
            "--distpath",
            str(dist_root),
        ],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if proc.returncode != 0:
        sys.stdout.write(proc.stdout[-4000:])
        sys.stderr.write(proc.stderr[-4000:])
        raise SystemExit("PyInstaller failed")
    app_dir = dist_root / APP_NAME
    exe = app_dir / f"{APP_NAME}.exe"
    if not exe.is_file():
        raise SystemExit(f"expected EXE missing: {exe}")
    return app_dir


def copy_assets(app_dir: Path, *, with_sqlite: bool, skip_bdd: bool) -> dict:
    copied = {"dirs": [], "files": [], "bdd_archives": 0, "bdd_sqlite": 0}
    for d in ASSET_DIRS:
        src = ROOT / d
        if src.is_dir():
            shutil.copytree(src, app_dir / d, dirs_exist_ok=True)
            copied["dirs"].append(d)
    for f in ASSET_FILES:
        src = ROOT / f
        if src.is_file():
            shutil.copy2(src, app_dir / f)
            copied["files"].append(f)
    if not skip_bdd:
        data_src = ROOT / "data"
        for game_dir in sorted(p for p in data_src.iterdir() if p.is_dir()):
            dst_game = app_dir / "data" / game_dir.name
            dst_game.mkdir(parents=True, exist_ok=True)
            for gz in game_dir.glob("*.gz"):
                shutil.copy2(gz, dst_game / gz.name)
                copied["bdd_archives"] += 1
            if with_sqlite:
                for db in game_dir.glob("bdd.sqlite"):
                    shutil.copy2(db, dst_game / db.name)
                    copied["bdd_sqlite"] += 1
    return copied


def copy_core_worker(app_dir: Path, core_exe_value: str | None) -> dict | None:
    if not core_exe_value:
        return None
    core_exe = Path(core_exe_value).expanduser().resolve()
    if not core_exe.is_file() or core_exe.name not in {"bethesda-plugin-core.exe", "bethesda-plugin-core"}:
        raise SystemExit(f"invalid Bethesda Plugin Core executable: {core_exe}")
    core_root = next(
        (
            parent
            for parent in core_exe.parents
            if (parent / "LICENSE").is_file()
            and (parent / "THIRD_PARTY_NOTICES.md").is_file()
            and (parent / "third_party_licenses").is_dir()
        ),
        None,
    )
    if core_root is None:
        raise SystemExit(f"core license bundle not found above executable: {core_exe}")

    core_bundle = app_dir / "core-licenses"
    core_bundle.mkdir(parents=True, exist_ok=True)
    shutil.copy2(core_exe, app_dir / core_exe.name)
    shutil.copy2(core_root / "LICENSE", core_bundle / "LICENSE")
    shutil.copy2(core_root / "THIRD_PARTY_NOTICES.md", core_bundle / "THIRD_PARTY_NOTICES.md")
    shutil.copytree(core_root / "third_party_licenses", core_bundle / "third_party_licenses", dirs_exist_ok=True)
    return {
        "executable": core_exe.name,
        "version_source": str(core_exe),
        "license_files": sum(1 for path in (core_bundle / "third_party_licenses").rglob("*") if path.is_file()),
    }


def stage_package(version: str, app_dir: Path) -> Path:
    release = ROOT / "release"
    pkg_root = release / f"{PKG_NAME}-{version}"
    if pkg_root.exists():
        shutil.rmtree(pkg_root)
    pkg_root.mkdir(parents=True)
    shutil.copytree(app_dir, pkg_root / APP_NAME, dirs_exist_ok=True)

    skill_dst = pkg_root / "skill" / APP_NAME
    skill_dst.mkdir(parents=True)
    for rel in SKILL_FILES:
        src = ROOT / rel
        if src.is_file():
            target = skill_dst / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)

    for f in ("INSTALL.md", "README.md", "LICENSE"):
        src = ROOT / f
        if src.is_file():
            shutil.copy2(src, pkg_root / f)
    return pkg_root


def make_zip(pkg_root: Path, version: str) -> Path:
    zip_path = ROOT / "release" / f"{PKG_NAME}-{version}.zip"
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in pkg_root.rglob("*"):
            if p.is_file():
                stat = p.stat()
                modified = time.localtime(stat.st_mtime)[:6]
                if modified[0] < 1980:
                    modified = (1980, 1, 1, 0, 0, 0)
                info = zipfile.ZipInfo(str(p.relative_to(pkg_root.parent)), modified)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = (stat.st_mode & 0xFFFF) << 16
                zf.writestr(info, p.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
    return zip_path


def _mcp_smoke(exe: Path, timeout: float = 40.0) -> dict:
    proc = subprocess.Popen(
        [str(exe), "mcp", "--stdio"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
    )
    assert proc.stdin and proc.stdout
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ]
    for m in msgs:
        proc.stdin.write(json.dumps(m) + "\n")
        proc.stdin.flush()

    tools: list = []
    server_name = ""
    deadline = time.time() + timeout
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            break
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if msg.get("id") == 1:
            server_name = (msg.get("result", {}).get("serverInfo", {}) or {}).get("name", "")
        if msg.get("id") == 2:
            tools = (msg.get("result", {}) or {}).get("tools", []) or []
            break
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        proc.kill()
    tool_names = sorted(t.get("name", "") for t in tools if t.get("name"))
    required_tools = {
        "bmt_engine_info",
        "bmt_plugin_inspect",
        "bmt_plugin_start",
        "bmt_plugin_finalize",
        "bmt_plugin_verify",
        "bmt_plugin_diff",
        "bmt_plugin_update_preview",
    }
    missing_required_tools = sorted(required_tools - set(tool_names))
    return {
        "server_name": server_name,
        "tool_count": len(tools),
        "tool_names": tool_names,
        "missing_required_tools": missing_required_tools,
    }


def smoke_from_cyrillic_space_path(zip_path: Path, version: str) -> dict:
    base = Path(tempfile.mkdtemp(prefix="set17_"))
    extract_root = base / "Проверка SET17" / "пробелы и кириллица"
    extract_root.mkdir(parents=True)
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(extract_root)
    exe = extract_root / f"{PKG_NAME}-{version}" / APP_NAME / f"{APP_NAME}.exe"
    if not exe.is_file():
        raise SystemExit(f"packaged EXE missing after extraction: {exe}")

    list_proc = subprocess.run(
        [str(exe), "--list-games"], capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=90,
    )
    games: list = []
    if list_proc.returncode == 0:
        try:
            games = json.loads(list_proc.stdout).get("games", [])
        except ValueError:
            pass
    mcp = _mcp_smoke(exe)
    doctor_proc = subprocess.run(
        [str(exe), "doctor", "--json"], capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=90,
    )
    plugin_core: dict = {"available": False, "compatible": False, "reason": "doctor_failed"}
    if doctor_proc.returncode == 0:
        try:
            doctor = json.loads(doctor_proc.stdout)
            plugin_core = doctor.get("plugin_core") or plugin_core
        except ValueError:
            plugin_core = {"available": False, "compatible": False, "reason": "invalid_doctor_json"}
    shutil.rmtree(base, ignore_errors=True)
    return {
        "extract_path_sample": str(exe.parent),
        "list_games_returncode": list_proc.returncode,
        "game_count": len(games),
        "game_ids": [g.get("game") for g in games],
        "mcp": mcp,
        "plugin_core": plugin_core,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default=read_version())
    ap.add_argument("--with-sqlite", action="store_true", help="also copy built data/<game>/bdd.sqlite (large)")
    ap.add_argument("--skip-bdd", action="store_true", help="do not bundle BDD archives (user supplies their own)")
    ap.add_argument("--skip-build", action="store_true", help="reuse existing dist/bethesda-translate")
    ap.add_argument(
        "--dist-root",
        default="dist",
        help="PyInstaller output root, useful when the default EXE directory is in use",
    )
    ap.add_argument(
        "--core-exe",
        help="optional built bethesda-plugin-core worker to bundle beside the portable BMT executable",
    )
    ap.add_argument(
        "--report-path",
        default="reports/set17_portable_build.json",
        help="write the machine-readable build report to this path",
    )
    args = ap.parse_args()

    started = time.time()
    dist_root = Path(args.dist_root)
    if not dist_root.is_absolute():
        dist_root = ROOT / dist_root
    app_dir = dist_root / APP_NAME if args.skip_build else run_pyinstaller(dist_root)
    assets = copy_assets(app_dir, with_sqlite=args.with_sqlite, skip_bdd=args.skip_bdd)
    bundled_core = copy_core_worker(app_dir, args.core_exe)
    pkg_root = stage_package(args.version, app_dir)
    zip_path = make_zip(pkg_root, args.version)
    zip_sha = sha256_file(zip_path)
    (ROOT / "release").mkdir(exist_ok=True)
    sums = ROOT / "release" / "SHA256SUMS.txt"
    sums.write_text(f"{zip_sha}  {zip_path.name}\n", encoding="utf-8")

    log("running cyrillic+space extraction smoke ...")
    smoke = smoke_from_cyrillic_space_path(zip_path, args.version)

    report = {
        "task": "SET-17",
        "date": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "version": args.version,
        "python": sys.version.split()[0],
        "zip": str(zip_path),
        "zip_bytes": zip_path.stat().st_size,
        "zip_sha256": zip_sha,
        "package_dir": str(pkg_root),
        "assets": assets,
        "plugin_core": bundled_core,
        "bdd_bundled": not args.skip_bdd,
        "sqlite_bundled": args.with_sqlite,
        "redistribution_note": "BDD are third-party 1C/Akella/Bethesda localization data; see packaging/REDISTRIBUTION.md",
        "smoke": smoke,
        "elapsed_s": round(time.time() - started, 1),
    }
    report_path = Path(args.report_path)
    if not report_path.is_absolute():
        report_path = ROOT / report_path
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    log(json.dumps({"zip": zip_path.name, "MB": round(zip_path.stat().st_size / 1e6, 1),
                    "games": smoke["game_count"], "mcp_tools": smoke["mcp"]["tool_count"],
                    "report": str(report_path)}, ensure_ascii=False))
    core_ok = bundled_core is None or (
        smoke["plugin_core"].get("available") and smoke["plugin_core"].get("compatible")
    )
    ok = smoke["game_count"] == 6 and not smoke["mcp"]["missing_required_tools"] and core_ok
    return 0 if ok else 3


if __name__ == "__main__":
    raise SystemExit(main())
