"""BMT project adapter for the Rust Bethesda plugin core.

This module owns only the bridge between the core's projection package and the
existing EET work-project lifecycle. Binary parsing and writing stay in Rust.
"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import subprocess
import sys
import threading
import tempfile
import uuid
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable


PLUGIN_STATE_REL = Path("state") / "plugin"
PLUGIN_META_NAME = "project.json"
CORE_GAME_ALIASES = {
    "fo4": "fallout4",
    "fallout4": "fallout4",
    "fo3": "fallout3",
    "fallout3": "fallout3",
    "fnv": "vegas",
    "newvegas": "vegas",
    "vegas": "vegas",
    "skyrim": "skyrim",
    "oblivion": "oblivion",
    "obl": "oblivion",
    "morrowind": "morrowind",
    "mw": "morrowind",
}
ENCODINGS = {"utf8", "windows1251", "windows1252"}


class PluginProjectError(RuntimeError):
    """A plugin project cannot safely proceed."""


class CoreWorkerClient:
    """Persistent stdio client for the Rust worker used by one BMT process."""

    def __init__(self, binary: Path) -> None:
        self.binary = binary.resolve()
        try:
            self.process = subprocess.Popen(
                [str(self.binary), "worker"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except OSError as exc:
            raise PluginProjectError(f"cannot start plugin core worker {self.binary}: {exc}") from exc
        self._responses: queue.Queue[str | None] = queue.Queue()
        self._stderr_chunks: list[str] = []
        self._stderr_lock = threading.Lock()
        self._request_lock = threading.Lock()
        self.broken = False
        self._reader = threading.Thread(target=self._read_stdout, name="bmt-plugin-core-stdout", daemon=True)
        self._stderr_reader = threading.Thread(target=self._read_stderr, name="bmt-plugin-core-stderr", daemon=True)
        self._reader.start()
        self._stderr_reader.start()

    def _read_stdout(self) -> None:
        stream = self.process.stdout
        if stream is None:
            self._responses.put(None)
            return
        try:
            for line in stream:
                self._responses.put(line)
        finally:
            self._responses.put(None)

    def _read_stderr(self) -> None:
        stream = self.process.stderr
        if stream is None:
            return
        for line in stream:
            with self._stderr_lock:
                self._stderr_chunks.append(line)
                if len(self._stderr_chunks) > 40:
                    del self._stderr_chunks[:-40]

    def request_batch(self, requests: list[dict[str, Any]], *, timeout_seconds: int = 600) -> list[dict[str, Any]]:
        if not requests:
            return []
        with self._request_lock:
            if self.process.poll() is not None or self.process.stdin is None:
                self.broken = True
                raise PluginProjectError(f"plugin core worker exited with code {self.process.returncode}: {self.stderr_tail()}")
            try:
                for request in requests:
                    self.process.stdin.write(json.dumps(request, ensure_ascii=False, separators=(",", ":")) + "\n")
                self.process.stdin.flush()
            except OSError as exc:
                self.broken = True
                raise PluginProjectError(f"cannot send request to plugin core worker: {exc}") from exc
            lines: list[str] = []
            for _ in requests:
                try:
                    line = self._responses.get(timeout=timeout_seconds)
                except queue.Empty as exc:
                    self.broken = True
                    raise PluginProjectError("plugin core worker request timed out") from exc
                if line is None:
                    self.broken = True
                    raise PluginProjectError(f"plugin core worker closed stdout: {self.stderr_tail()}")
                lines.append(line)
            return _decode_core_responses(requests, lines)

    def stderr_tail(self) -> str:
        with self._stderr_lock:
            return "".join(self._stderr_chunks).strip()[-4000:]

    def close(self) -> None:
        if self.process.poll() is None:
            if self.process.stdin is not None:
                try:
                    self.process.stdin.close()
                except OSError:
                    pass
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                try:
                    self.process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=2)
        self._reader.join(timeout=1)
        self._stderr_reader.join(timeout=1)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            if stream is not None and not stream.closed:
                try:
                    stream.close()
                except OSError:
                    pass


_CORE_CLIENT_CONTEXT = threading.local()


@contextmanager
def use_core_worker(client: CoreWorkerClient):
    previous = getattr(_CORE_CLIENT_CONTEXT, "client", None)
    _CORE_CLIENT_CONTEXT.client = client
    try:
        yield
    finally:
        _CORE_CLIENT_CONTEXT.client = previous


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@contextmanager
def plugin_project_lock(work_dir: str | Path):
    """Serialize plugin project creation/resume and final output assembly.

    The OS releases this advisory lock when its owning process exits. The lock
    file itself is intentionally retained so a waiter cannot lock an unlinked
    inode while another process has the project open.
    """
    lock_dir = Path(work_dir).expanduser().resolve() / PLUGIN_STATE_REL
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / ".project.lock"
    stream = lock_path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt

            stream.seek(0, os.SEEK_END)
            if stream.tell() == 0:
                stream.write(b"\0")
                stream.flush()
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise PluginProjectError(f"plugin project is busy: {Path(work_dir).resolve()}") from exc
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise PluginProjectError(f"plugin project is busy: {Path(work_dir).resolve()}") from exc
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
    finally:
        stream.close()


def resolve_core_binary(explicit: str | Path | None = None) -> Path:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    configured = os.environ.get("BETHESDA_PLUGIN_CORE_EXE", "").strip()
    if configured:
        candidates.append(Path(configured))
    repo_dir = Path(__file__).resolve().parents[1]
    core_dir = repo_dir.parent / "bethesda-plugin-core"
    executable = "bethesda-plugin-core.exe" if os.name == "nt" else "bethesda-plugin-core"
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / executable)
    candidates.extend((
        core_dir / "target" / "release" / executable,
        core_dir / "target" / "debug" / executable,
    ))
    for candidate in candidates:
        resolved = candidate.expanduser().resolve()
        if resolved.is_file():
            return resolved
    raise PluginProjectError(
        "Bethesda plugin core worker was not found. Set BETHESDA_PLUGIN_CORE_EXE "
        "to the built bethesda-plugin-core executable."
    )


def core_game(game: str) -> str:
    normalized = str(game).strip().casefold().replace("-", "").replace("_", "")
    try:
        return CORE_GAME_ALIASES[normalized]
    except KeyError as exc:
        raise PluginProjectError(f"unsupported game profile for plugin core: {game!r}") from exc


def plugin_core_doctor(core_binary: str | Path | None = None) -> dict[str, Any]:
    """Report plugin-core availability and wire compatibility without a plugin file."""
    try:
        binary = resolve_core_binary(core_binary)
        info = run_core_requests(binary, [_request("info", {})])[0]
    except PluginProjectError as exc:
        return {
            "available": False,
            "compatible": False,
            "status": "unavailable",
            "reason": str(exc),
            "required_for": "direct ESP/ESM/ESL mode only",
        }
    expected_games = {"morrowind", "oblivion", "fallout3", "vegas", "skyrim", "fallout4"}
    games = {str(value) for value in info.get("games", [])} if isinstance(info.get("games"), list) else set()
    protocol = info.get("protocol_version")
    schema = info.get("package_schema_version")
    compatible = protocol == 1 and schema == 1 and expected_games.issubset(games)
    return {
        "available": True,
        "compatible": compatible,
        "status": "ready" if compatible else "incompatible",
        "executable": str(binary),
        "core_version": str(info.get("core_version") or "unknown"),
        "protocol_version": protocol,
        "package_schema_version": schema,
        "games": sorted(games),
        "features": info.get("features") if isinstance(info.get("features"), dict) else {},
        "required_for": "direct ESP/ESM/ESL mode only",
    }


def run_core_requests(
    binary: Path,
    requests: Iterable[dict[str, Any]],
    *,
    timeout_seconds: int = 600,
) -> list[dict[str, Any]]:
    """Send a bounded operation batch through one Rust worker process."""
    request_list = list(requests)
    if not request_list:
        return []
    persistent = getattr(_CORE_CLIENT_CONTEXT, "client", None)
    if isinstance(persistent, CoreWorkerClient) and persistent.binary == binary.resolve():
        return persistent.request_batch(request_list, timeout_seconds=timeout_seconds)
    payload = "".join(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n" for item in request_list)
    try:
        completed = subprocess.run(
            [str(binary), "worker"],
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PluginProjectError(f"cannot run plugin core worker: {exc}") from exc
    if completed.returncode != 0:
        detail = completed.stderr.strip()[-4000:]
        raise PluginProjectError(f"plugin core worker exited {completed.returncode}: {detail}")
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    if len(lines) != len(request_list):
        raise PluginProjectError(
            f"plugin core protocol returned {len(lines)} response(s) for {len(request_list)} request(s)"
        )
    return _decode_core_responses(request_list, lines)


def _decode_core_responses(request_list: list[dict[str, Any]], lines: list[str]) -> list[dict[str, Any]]:
    if len(lines) != len(request_list):
        raise PluginProjectError(
            f"plugin core protocol returned {len(lines)} response(s) for {len(request_list)} request(s)"
        )
    responses: list[dict[str, Any]] = []
    for index, line in enumerate(lines):
        try:
            response = json.loads(line)
        except ValueError as exc:
            raise PluginProjectError(f"plugin core returned invalid JSON on response {index + 1}") from exc
        if not isinstance(response, dict) or response.get("request_id") != request_list[index].get("request_id"):
            raise PluginProjectError(f"plugin core response {index + 1} has a mismatched request_id")
        if response.get("ok") is not True:
            error = response.get("error") if isinstance(response.get("error"), dict) else {}
            code = str(error.get("code") or "CORE_ERROR")
            message = str(error.get("message") or "plugin core operation failed")
            raise PluginProjectError(f"plugin core {code}: {message}")
        result = response.get("result")
        if not isinstance(result, dict):
            raise PluginProjectError(f"plugin core response {index + 1} has no result object")
        responses.append(result)
    return responses


def _request(operation: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "protocol_version": 1,
        "request_id": str(uuid.uuid4()),
        "operation": operation,
        "arguments": arguments,
    }


def _meta_path(work_dir: Path) -> Path:
    return work_dir / PLUGIN_STATE_REL / PLUGIN_META_NAME


def _read_plugin_meta(work_dir: Path) -> dict[str, Any] | None:
    path = _meta_path(work_dir)
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise PluginProjectError(f"cannot read plugin project metadata {path}: {exc}") from exc
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise PluginProjectError(f"unsupported plugin project metadata schema in {path}")
    return value


def assert_plugin_source_current(work_dir: str | Path) -> dict[str, Any] | None:
    """Reject queue work when its binary source, package, or localized inputs drift."""
    work = Path(work_dir).resolve()
    metadata = _read_plugin_meta(work)
    if metadata is None:
        return None
    source = Path(str(metadata.get("source_plugin_path") or ""))
    if not source.is_file() or sha256_file(source) != metadata.get("source_sha256"):
        raise PluginProjectError("source plugin changed or disappeared; task dispatch is blocked")
    package = Path(str(metadata.get("projection_package_path") or ""))
    if not package.is_file() or sha256_file(package) != metadata.get("projection_package_sha256"):
        raise PluginProjectError("plugin projection package changed or disappeared; task dispatch is blocked")
    source_xml = Path(str(metadata.get("source_xml_path") or ""))
    if not source_xml.is_file() or sha256_file(source_xml) != metadata.get("source_xml_sha256"):
        raise PluginProjectError("plugin EET projection changed or disappeared; task dispatch is blocked")
    row_map_value = metadata.get("xml_row_map_path")
    if row_map_value:
        row_map = Path(str(row_map_value))
        if not row_map.is_file() or sha256_file(row_map) != metadata.get("xml_row_map_sha256"):
            raise PluginProjectError("XML-to-plugin row map changed or disappeared; task dispatch is blocked")
        if (
            metadata.get("xml_row_map_source_xml_sha256") != metadata.get("source_xml_sha256")
            or metadata.get("xml_row_map_projection_sha256") != metadata.get("projection_package_sha256")
        ):
            raise PluginProjectError("XML-to-plugin row map is bound to different source data")
    for table in metadata.get("localized_tables", []):
        table_path = Path(str(table.get("source_path") or ""))
        if not table_path.is_file() or sha256_file(table_path) != table.get("source_sha256"):
            raise PluginProjectError(f"localized source table changed or disappeared; task dispatch is blocked: {table_path}")
    return metadata


def _write_json_atomic(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        if path.exists():
            existing = path.read_bytes()
            if existing == encoded:
                temporary.unlink(missing_ok=True)
                return
            raise PluginProjectError(f"refusing to replace existing plugin metadata {path}")
        os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _normalized_localized_tables(values: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in values or []:
        if not isinstance(item, dict):
            raise PluginProjectError("localized_tables entries must be objects")
        kind = str(item.get("kind") or "").strip().casefold()
        source = str(item.get("source_path") or item.get("path") or "").strip()
        if kind not in {"strings", "dlstrings", "ilstrings"} or not source:
            raise PluginProjectError("each localized table needs kind and source_path")
        if kind in seen:
            raise PluginProjectError(f"duplicate localized table kind {kind}")
        path = Path(source).expanduser().resolve()
        if not path.is_file():
            raise PluginProjectError(f"localized source table does not exist: {path}")
        seen.add(kind)
        result.append({"kind": kind, "source_path": str(path)})
    return result


def _invoke_bmt_start(tool: Any, source_xml: Path, work_dir: Path, only: str | None) -> None:
    from argparse import Namespace
    from contextlib import redirect_stdout
    from io import StringIO

    args = Namespace(mod_xml=str(source_xml), work=str(work_dir), only=only)
    output = StringIO()
    try:
        with redirect_stdout(output):
            tool.cmd_start(args)
    except SystemExit as exc:
        if exc.code not in (0, None):
            raise PluginProjectError(output.getvalue().strip() or f"BMT start failed with exit code {exc.code}") from exc


def _build_metadata(
    *,
    source: Path,
    source_hash: str,
    game_name: str,
    package_path: Path,
    xml_path: Path,
    encoding: str,
    table_sources: list[dict[str, str]],
    binary: Path,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "source_mode": "plugin",
        "game": game_name,
        "source_plugin_path": str(source),
        "source_sha256": source_hash,
        "projection_package_path": str(package_path),
        "projection_package_sha256": sha256_file(package_path),
        "source_xml_path": str(xml_path),
        "source_xml_sha256": sha256_file(xml_path),
        "encoding": encoding,
        "localized_tables": [
            {**table, "source_sha256": sha256_file(Path(table["source_path"]))}
            for table in table_sources
        ],
        "core_binary_path": str(binary),
    }


def _bind_manifest(tool: Any, work: Path, metadata: dict[str, Any]) -> None:
    manifest_path = work / "manifest.json"
    if not manifest_path.is_file():
        raise PluginProjectError("BMT start did not create its manifest")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise PluginProjectError(f"cannot read BMT manifest {manifest_path}: {exc}") from exc
    if not isinstance(manifest, dict):
        raise PluginProjectError("BMT created an invalid project manifest")
    if Path(str(manifest.get("mod_xml") or "")).resolve() != Path(str(metadata["source_xml_path"])).resolve():
        raise PluginProjectError("BMT manifest points to an XML file outside the plugin project projection")
    manifest["source_mode"] = "plugin"
    plugin_binding = {
        "metadata_path": str(_meta_path(work)),
        "source_sha256": metadata["source_sha256"],
        "projection_package_sha256": metadata["projection_package_sha256"],
        "game": metadata["game"],
    }
    if isinstance(metadata.get("update"), dict):
        plugin_binding["update"] = metadata["update"]
    manifest["plugin_project"] = plugin_binding
    tool._write_json_atomic(manifest_path, manifest)


def start_plugin_project(
    tool: Any,
    *,
    game: str,
    plugin_path: str | Path,
    work_dir: str | Path,
    encoding: str,
    only: str | None = None,
    localized_tables: list[dict[str, Any]] | None = None,
    core_binary: str | Path | None = None,
) -> dict[str, Any]:
    source = Path(plugin_path).expanduser().resolve()
    work = Path(work_dir).expanduser().resolve()
    if not source.is_file():
        raise PluginProjectError(f"source plugin does not exist: {source}")
    if encoding not in ENCODINGS:
        raise PluginProjectError(f"encoding must be one of {', '.join(sorted(ENCODINGS))}")
    binary = resolve_core_binary(core_binary)
    game_name = core_game(game)
    source_hash = sha256_file(source)
    table_sources = _normalized_localized_tables(localized_tables)
    metadata = _read_plugin_meta(work)
    project_manifest = work / "manifest.json"
    projection_dir = work / PLUGIN_STATE_REL

    if metadata is not None:
        package_path = Path(str(metadata.get("projection_package_path") or "")).resolve()
        xml_path = Path(str(metadata.get("source_xml_path") or "")).resolve()
        if metadata.get("game") != game_name:
            raise PluginProjectError("existing plugin project uses a different game profile")
        if Path(str(metadata.get("source_plugin_path") or "")).resolve() != source:
            raise PluginProjectError("existing plugin project is bound to a different source plugin path")
        if metadata.get("source_sha256") != source_hash:
            raise PluginProjectError(
                "source plugin changed since this project was created. Keep this work directory for the old source "
                "and start a new project or run an explicit plugin update workflow."
            )
        if not package_path.is_file() or not xml_path.is_file():
            raise PluginProjectError("plugin package or EET projection is missing from existing work")
        if sha256_file(package_path) != metadata.get("projection_package_sha256"):
            raise PluginProjectError("projection package changed since plugin project creation")
        if sha256_file(xml_path) != metadata.get("source_xml_sha256"):
            raise PluginProjectError("EET projection changed since plugin project creation")
        if metadata.get("encoding") != encoding:
            raise PluginProjectError("existing plugin project uses a different text encoding")
        stored_tables = metadata.get("localized_tables") or []
        for table in stored_tables:
            table_path = Path(str(table.get("source_path") or ""))
            if not table_path.is_file() or sha256_file(table_path) != table.get("source_sha256"):
                raise PluginProjectError(f"localized source table changed or disappeared: {table_path}")
        if table_sources:
            requested = {(item["kind"], item["source_path"]) for item in table_sources}
            stored = {(str(item.get("kind")), str(Path(str(item.get("source_path") or "")).resolve())) for item in stored_tables}
            if requested != stored:
                raise PluginProjectError("existing plugin project uses a different localized table set")
        existing_manifest = json.loads(project_manifest.read_text(encoding="utf-8")) if project_manifest.is_file() else {}
        requested_scope = sorted(value.strip() for value in (only or "").split(",") if value.strip())
        saved_scope = sorted(str(value) for value in (existing_manifest.get("only_kinds") or [])) if isinstance(existing_manifest, dict) else []
        if requested_scope and requested_scope != saved_scope:
            raise PluginProjectError("plugin-start cannot change the scope of an existing work project; use BMT extend-scope")
        _invoke_bmt_start(tool, xml_path, work, only)
        _bind_manifest(tool, work, metadata)
        return {"ok": True, "action": "resume", "work": str(work), "plugin": str(source), "source_sha256": source_hash}

    if project_manifest.exists() or (work / "state" / "project.sqlite").exists():
        raise PluginProjectError("work directory already contains a non-plugin BMT project")

    projection_dir.mkdir(parents=True, exist_ok=True)
    attempt = uuid.uuid4().hex[:12]
    package_path = projection_dir / f"projection-{attempt}.json"
    xml_path = projection_dir / f"source-{attempt}.xml"
    args: dict[str, Any] = {
        "game": game_name,
        "input_path": str(source),
        "package_path": str(package_path),
        "xml_path": str(xml_path),
        "encoding": encoding,
    }
    if only:
        args["only"] = [value.strip() for value in only.split(",") if value.strip()]
    if table_sources:
        args["localized_tables"] = table_sources
    extracted = run_core_requests(binary, [_request("extract", args)])[0]
    if extracted.get("extraction_complete") is not True:
        raise PluginProjectError(
            "plugin extraction is incomplete. Inspect state/plugin/projection.json diagnostics and provide required "
            "localized tables or resolve unsupported fields before translation."
        )
    meta = _build_metadata(
        source=source,
        source_hash=source_hash,
        game_name=game_name,
        package_path=package_path,
        xml_path=xml_path,
        encoding=encoding,
        table_sources=table_sources,
        binary=binary,
    )
    _write_json_atomic(_meta_path(work), meta)
    _invoke_bmt_start(tool, xml_path, work, only)
    _bind_manifest(tool, work, meta)
    return {
        "ok": True,
        "action": "prepared",
        "work": str(work),
        "plugin": str(source),
        "source_sha256": source_hash,
        "entry_count": extracted.get("entry_count"),
        "localized_table_count": extracted.get("localized_table_count", 0),
        "projection_package_path": str(package_path),
    }


def _write_bytes_no_replace(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)
    except FileExistsError as exc:
        raise PluginProjectError(f"refusing to replace existing migration artifact {path}") from exc
    finally:
        temporary.unlink(missing_ok=True)


def _xml_projection_row_map(xml_rows: list[Any], projection_rows: list[Any]) -> list[dict[str, Any]]:
    """Map plugin projection rows to EET rows without relying on row order.

    Exact source-text matches are preferred. A unique record/field locator may
    bind a changed source row for reporting, but it never authorizes carrying
    its translation into the plugin.
    """
    def xml_value(row: Any, name: str) -> str:
        value = row.findtext(name)
        return value if isinstance(value, str) else ""

    def projection_value(row: dict[str, Any], name: str) -> str:
        value = row.get(name, "")
        return "" if value is None else str(value)

    exact_xml: dict[tuple[str, str, str, str], list[int]] = defaultdict(list)
    exact_projection: dict[tuple[str, str, str, str], list[int]] = defaultdict(list)
    locator_xml: dict[tuple[str, str, str, str], list[int]] = defaultdict(list)
    locator_projection: dict[tuple[str, str, str, str], list[int]] = defaultdict(list)

    def exact_key_from_xml(row: Any) -> tuple[str, str, str, str]:
        return (xml_value(row, "GRUP").strip().upper(), xml_value(row, "ID").strip().upper(),
                xml_value(row, "CHAMP").strip().upper(), xml_value(row, "ORIGINAL"))

    def exact_key_from_projection(row: dict[str, Any]) -> tuple[str, str, str, str]:
        return (projection_value(row, "grup").strip().upper(), projection_value(row, "id").strip().upper(),
                projection_value(row, "champ").strip().upper(), projection_value(row, "original"))

    def locator_key_from_xml(row: Any) -> tuple[str, str, str, str]:
        return (xml_value(row, "GRUP").strip().upper(), xml_value(row, "ID").strip().upper(),
                xml_value(row, "CHAMP").strip().upper(), xml_value(row, "INDEX").strip())

    def locator_key_from_projection(row: dict[str, Any]) -> tuple[str, str, str, str]:
        return (projection_value(row, "grup").strip().upper(), projection_value(row, "id").strip().upper(),
                projection_value(row, "champ").strip().upper(), projection_value(row, "index").strip())

    for index, row in enumerate(xml_rows):
        exact_xml[exact_key_from_xml(row)].append(index)
        locator_xml[locator_key_from_xml(row)].append(index)
    for index, row in enumerate(projection_rows):
        if not isinstance(row, dict):
            raise PluginProjectError(f"invalid projection row at index {index}")
        exact_projection[exact_key_from_projection(row)].append(index)
        locator_projection[locator_key_from_projection(row)].append(index)

    mapping: list[dict[str, Any] | None] = [None] * len(projection_rows)
    used_xml: set[int] = set()
    for key in exact_projection.keys() & exact_xml.keys():
        projection_indices = exact_projection[key]
        xml_indices = exact_xml[key]
        if len(projection_indices) == 1 and len(xml_indices) == 1:
            projection_index, xml_index = projection_indices[0], xml_indices[0]
            mapping[projection_index] = {
                "projection_index": projection_index,
                "xml_index": xml_index,
                "match": "exact_source",
            }
            used_xml.add(xml_index)

    for key in locator_projection.keys() & locator_xml.keys():
        projection_indices = [i for i in locator_projection[key] if mapping[i] is None]
        xml_indices = [i for i in locator_xml[key] if i not in used_xml]
        if len(projection_indices) != 1 or len(xml_indices) != 1:
            continue
        projection_index, xml_index = projection_indices[0], xml_indices[0]
        same_source = exact_key_from_projection(projection_rows[projection_index]) == exact_key_from_xml(xml_rows[xml_index])
        mapping[projection_index] = {
            "projection_index": projection_index,
            "xml_index": xml_index,
            "match": "exact_source" if same_source else "source_changed",
        }
        used_xml.add(xml_index)

    return [value or {"projection_index": index, "xml_index": None, "match": "unmatched"}
            for index, value in enumerate(mapping)]


def _load_xml_projection_row_map(metadata: dict[str, Any], projection_count: int) -> list[dict[str, Any]]:
    raw_path = metadata.get("xml_row_map_path")
    if not raw_path:
        return [
            {"projection_index": index, "xml_index": index, "match": "exact_source"}
            for index in range(projection_count)
        ]
    path = Path(str(raw_path)).resolve()
    if not path.is_file() or sha256_file(path) != metadata.get("xml_row_map_sha256"):
        raise PluginProjectError("XML-to-plugin row map is missing or changed")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise PluginProjectError(f"cannot read XML-to-plugin row map: {exc}") from exc
    mappings = payload.get("rows") if isinstance(payload, dict) else None
    if (
        not isinstance(payload, dict)
        or payload.get("source_xml_sha256") != metadata.get("source_xml_sha256")
        or payload.get("source_xml_sha256") != metadata.get("xml_row_map_source_xml_sha256")
        or payload.get("projection_package_sha256") != metadata.get("projection_package_sha256")
        or payload.get("projection_package_sha256") != metadata.get("xml_row_map_projection_sha256")
    ):
        raise PluginProjectError("XML-to-plugin row map is bound to different source data")
    if not isinstance(mappings, list) or len(mappings) != projection_count:
        raise PluginProjectError("XML-to-plugin row map has an invalid row count")
    seen_projection: set[int] = set()
    seen_xml: set[int] = set()
    for index, row in enumerate(mappings):
        if not isinstance(row, dict) or row.get("projection_index") != index:
            raise PluginProjectError(f"XML-to-plugin row map is invalid at projection row {index}")
        if row.get("match") not in {"exact_source", "source_changed", "unmatched"}:
            raise PluginProjectError(f"XML-to-plugin row map has an invalid match status at projection row {index}")
        xml_index = row.get("xml_index")
        if xml_index is not None:
            if not isinstance(xml_index, int) or xml_index < 0 or xml_index in seen_xml:
                raise PluginProjectError(f"XML-to-plugin row map reuses or invalidates XML row at projection row {index}")
            seen_xml.add(xml_index)
            if row.get("match") == "unmatched":
                raise PluginProjectError(f"XML-to-plugin row map marks a matched row as unmatched at projection row {index}")
        elif row.get("match") != "unmatched":
            raise PluginProjectError(f"XML-to-plugin row map omits a required XML index at projection row {index}")
        seen_projection.add(index)
    if len(seen_projection) != projection_count:
        raise PluginProjectError("XML-to-plugin row map does not cover every projection row")
    return mappings


def migrate_xml_project_to_plugin(
    tool: Any,
    *,
    game: str,
    plugin_path: str | Path,
    work_dir: str | Path,
    encoding: str,
    localized_tables: list[dict[str, Any]] | None = None,
    core_binary: str | Path | None = None,
) -> dict[str, Any]:
    """Attach a binary source to an existing XML project using a verified row map.

    Exact source matches may carry translations. A unique field locator with a
    changed source is retained for review and never carries its translation.
    """
    work = Path(work_dir).expanduser().resolve()
    source = Path(plugin_path).expanduser().resolve()
    if not source.is_file():
        raise PluginProjectError(f"source plugin does not exist: {source}")
    existing = _read_plugin_meta(work)
    if existing is not None:
        result = start_plugin_project(
            tool,
            game=game,
            plugin_path=source,
            work_dir=work,
            encoding=encoding,
            localized_tables=localized_tables,
            core_binary=core_binary,
        )
        return {**result, "migration_already_applied": True}

    manifest_path = work / "manifest.json"
    backup_path = work / "orig_backup.xml"
    if not manifest_path.is_file() or not backup_path.is_file():
        raise PluginProjectError("XML migration requires an existing BMT manifest and orig_backup.xml")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise PluginProjectError(f"cannot read existing BMT manifest {manifest_path}: {exc}") from exc
    if not isinstance(manifest, dict):
        raise PluginProjectError("existing BMT manifest must be a JSON object")
    source_xml_value = str(manifest.get("mod_xml") or "").strip()
    if not source_xml_value:
        raise PluginProjectError("existing BMT manifest does not identify its XML source")
    source_xml = Path(source_xml_value).expanduser().resolve()
    if not source_xml.is_file():
        raise PluginProjectError(
            "the original XML source recorded by this work project is unavailable; migration will not rebind state"
        )
    expected_xml_hash = str(manifest.get("source_xml_sha256") or "").casefold().removeprefix("sha256:")
    actual_xml_hash = sha256_file(source_xml)
    if not expected_xml_hash or actual_xml_hash != expected_xml_hash or sha256_file(backup_path) != expected_xml_hash:
        raise PluginProjectError("existing XML source or backup no longer matches the BMT manifest")

    saved_scope = manifest.get("only_kinds") or []
    if not isinstance(saved_scope, list) or any(not isinstance(item, str) for item in saved_scope):
        raise PluginProjectError("existing BMT manifest has an invalid only_kinds scope")
    binary = resolve_core_binary(core_binary)
    game_name = core_game(game)
    tables = _normalized_localized_tables(localized_tables)
    attempt = uuid.uuid4().hex[:12]
    work_plugin_state = work / PLUGIN_STATE_REL
    persisted_package = work_plugin_state / f"migration-projection-{attempt}.json"
    persisted_row_map: Path | None = None
    try:
        with tempfile.TemporaryDirectory(prefix="bmt-plugin-migrate-") as temporary:
            temporary_root = Path(temporary)
            temporary_package = temporary_root / "projection.json"
            temporary_xml = temporary_root / "source.xml"
            extract_args: dict[str, Any] = {
                "game": game_name,
                "input_path": str(source),
                "package_path": str(temporary_package),
                "xml_path": str(temporary_xml),
                "encoding": encoding,
            }
            if saved_scope:
                extract_args["only"] = saved_scope
            if tables:
                extract_args["localized_tables"] = tables
            extracted = run_core_requests(binary, [_request("extract", extract_args)])[0]
            if extracted.get("extraction_complete") is not True:
                raise PluginProjectError(
                    "plugin extraction is incomplete; the XML project was left unchanged and migration was not applied"
                )
            try:
                projection = json.loads(temporary_package.read_text(encoding="utf-8"))
            except (OSError, ValueError, UnicodeError) as exc:
                raise PluginProjectError(f"cannot read extracted projection package: {exc}") from exc
            rows = projection.get("rows") if isinstance(projection, dict) else None
            package = projection.get("package") if isinstance(projection, dict) else None
            entries = package.get("entries") if isinstance(package, dict) else None
            if not isinstance(rows, list) or not isinstance(entries, list) or len(rows) != len(entries):
                raise PluginProjectError("extracted plugin package has inconsistent row and entry counts")
            try:
                xml_rows = tool._parse_eet_xml(source_xml).findall("ESP")
            except Exception as exc:
                raise PluginProjectError(f"cannot parse the existing XML project source: {exc}") from exc
            if len(rows) != len(entries):
                raise PluginProjectError("extracted plugin package has inconsistent row and entry counts")
            row_map = _xml_projection_row_map(xml_rows, rows)
            for index, (projection_row, entry) in enumerate(zip(rows, entries, strict=True)):
                if not isinstance(projection_row, dict) or not isinstance(entry, dict):
                    raise PluginProjectError(f"invalid plugin projection identity at row {index}")
                if entry.get("id") != projection_row.get("entry_id"):
                    raise PluginProjectError(f"plugin package entry identity mismatch at row {index}")
            from translator.mod_update import load_previous_work_snapshot
            try:
                _saved_manifest, saved_records, _snapshot_meta = load_previous_work_snapshot(work)
            except ValueError as exc:
                raise PluginProjectError(f"cannot read existing XML translation state: {exc}") from exc
            if len(saved_records) != len(xml_rows):
                raise PluginProjectError("existing XML work state does not match orig_backup.xml")
            eligible_translations = sum(
                1 for row in row_map
                if row["match"] == "exact_source"
                and isinstance(row.get("xml_index"), int)
                and bool(saved_records[row["xml_index"]].translation.strip())
            )
            exact_matches = sum(row["match"] == "exact_source" for row in row_map)
            changed_matches = sum(row["match"] == "source_changed" for row in row_map)
            unmatched_rows = sum(row["match"] == "unmatched" for row in row_map)

            map_payload = {
                "schema_version": 1,
                "source_xml_sha256": expected_xml_hash,
                "projection_package_sha256": sha256_file(temporary_package),
                "rows": row_map,
            }
            map_bytes = (json.dumps(map_payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
            map_hash = hashlib.sha256(map_bytes).hexdigest()

            _invoke_bmt_start(tool, source_xml, work, ",".join(saved_scope) if saved_scope else None)
            work_plugin_state.mkdir(parents=True, exist_ok=True)
            package_bytes = temporary_package.read_bytes()
            _write_bytes_no_replace(persisted_package, package_bytes)
            persisted_row_map = work_plugin_state / f"migration-row-map-{map_hash[:12]}.json"
            _write_bytes_no_replace(persisted_row_map, map_bytes)

    except BaseException:
        persisted_package.unlink(missing_ok=True)
        if persisted_row_map is not None:
            persisted_row_map.unlink(missing_ok=True)
        raise

    metadata = _build_metadata(
        source=source,
        source_hash=sha256_file(source),
        game_name=game_name,
        package_path=persisted_package,
        xml_path=source_xml,
        encoding=encoding,
        table_sources=tables,
        binary=binary,
    )
    metadata["migration"] = {
        "source_mode": "xml",
        "row_match": "unique_source_then_record_field",
        "matched_rows": exact_matches + changed_matches,
        "exact_source_matches": exact_matches,
        "changed_source_matches": changed_matches,
        "unmatched_projection_rows": unmatched_rows,
        "existing_translation_rows": eligible_translations,
        "bmt_state_preserved": True,
        "glossary_state_preserved": True,
    }
    metadata["xml_row_map_path"] = str(persisted_row_map)
    metadata["xml_row_map_sha256"] = sha256_file(persisted_row_map)
    metadata["xml_row_map_source_xml_sha256"] = expected_xml_hash
    metadata["xml_row_map_projection_sha256"] = metadata["projection_package_sha256"]
    try:
        _write_json_atomic(_meta_path(work), metadata)
        _bind_manifest(tool, work, metadata)
    except BaseException:
        _meta_path(work).unlink(missing_ok=True)
        persisted_package.unlink(missing_ok=True)
        persisted_row_map.unlink(missing_ok=True)
        raise
    return {
        "ok": True,
        "action": "migrated_xml_project",
        "work": str(work),
        "plugin": str(source),
        "source_sha256": metadata["source_sha256"],
        "matched_rows": exact_matches + changed_matches,
        "exact_source_matches": exact_matches,
        "changed_source_matches": changed_matches,
        "unmatched_projection_rows": unmatched_rows,
        "existing_translation_rows": eligible_translations,
        "bmt_state_preserved": True,
        "glossary_state_preserved": True,
        "projection_package_path": str(persisted_package),
    }


def _translated_projection_package(
    tool: Any,
    work: Path,
    metadata: dict[str, Any],
    finalized_xml: Path,
) -> tuple[Path, int]:
    package_path = Path(str(metadata.get("projection_package_path") or "")).resolve()
    if not package_path.is_file() or sha256_file(package_path) != metadata.get("projection_package_sha256"):
        raise PluginProjectError("projection package is missing or changed since plugin extraction")
    try:
        projection = json.loads(package_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise PluginProjectError(f"cannot read projection package: {exc}") from exc
    if not isinstance(projection, dict):
        raise PluginProjectError("projection package is not a JSON object")
    rows = projection.get("rows")
    package = projection.get("package")
    entries = package.get("entries") if isinstance(package, dict) else None
    if not isinstance(rows, list) or not isinstance(entries, list) or len(rows) != len(entries):
        raise PluginProjectError("projection package row and translation-entry counts do not match")
    source_root = tool._parse_eet_xml(Path(str(metadata["source_xml_path"])))
    final_root = tool._parse_eet_xml(finalized_xml)
    source_rows = source_root.findall("ESP")
    final_rows = final_root.findall("ESP")
    if len(final_rows) != len(source_rows):
        raise PluginProjectError("BMT output row count changed during plugin migration")
    row_map = _load_xml_projection_row_map(metadata, len(rows))

    immutable_fields = ("GRUP", "ID", "CHAMP", "ORIGINAL")
    translated_count = 0
    for index, (project_row, entry, row_binding) in enumerate(zip(rows, entries, row_map, strict=True)):
        if not isinstance(project_row, dict) or not isinstance(entry, dict):
            raise PluginProjectError(f"invalid projection mapping at row {index}")
        entry_id = project_row.get("entry_id")
        if entry.get("id") != entry_id:
            raise PluginProjectError(f"projection entry identity mismatch at row {index}")
        if row_binding.get("match") != "exact_source" or not isinstance(row_binding.get("xml_index"), int):
            continue
        xml_index = row_binding["xml_index"]
        if xml_index >= len(source_rows):
            raise PluginProjectError(f"XML-to-plugin row map points outside source XML at projection row {index}")
        source_row = source_rows[xml_index]
        final_row = final_rows[xml_index]
        expected = {
            "GRUP": project_row.get("grup", ""),
            "ID": project_row.get("id", ""),
            "CHAMP": project_row.get("champ", ""),
            "ORIGINAL": project_row.get("original", ""),
        }
        for field in immutable_fields:
            source_value = source_row.findtext(field) or ""
            final_value = final_row.findtext(field) or ""
            if source_value != expected[field] or final_value != source_value:
                raise PluginProjectError(f"BMT output changed mapped immutable {field} at projection row {index}")
        translation = final_row.findtext("TRADUIT") or ""
        if not translation:
            continue
        project_row["traduit"] = translation
        entry["translation"] = translation
        translated_count += 1
    encoded = (json.dumps(projection, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    target = work / PLUGIN_STATE_REL / f"projection-final-{digest[:16]}.json"
    if target.exists():
        if target.read_bytes() != encoded:
            raise PluginProjectError("final projection package path contains different data")
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("xb") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    return target, translated_count


def finalize_plugin_project(
    tool: Any,
    *,
    work_dir: str | Path,
    output_path: str | Path,
    localized_outputs: list[dict[str, Any]] | None = None,
    core_binary: str | Path | None = None,
) -> dict[str, Any]:
    work = Path(work_dir).expanduser().resolve()
    metadata = _read_plugin_meta(work)
    if metadata is None:
        raise PluginProjectError("work directory is not a plugin-backed BMT project")
    source = Path(str(metadata.get("source_plugin_path") or "")).resolve()
    if not source.is_file() or sha256_file(source) != metadata.get("source_sha256"):
        raise PluginProjectError("source plugin changed or disappeared since this project was created")
    if sha256_file(Path(str(metadata.get("source_xml_path") or ""))) != metadata.get("source_xml_sha256"):
        raise PluginProjectError("EET projection changed since plugin project creation")
    binary = resolve_core_binary(core_binary or metadata.get("core_binary_path"))
    source_xml = Path(str(metadata["source_xml_path"]))
    translated_xml = work / PLUGIN_STATE_REL / f"translated-{uuid.uuid4().hex}.xml"

    from argparse import Namespace
    from contextlib import redirect_stdout
    from io import StringIO

    output = StringIO()
    try:
        with redirect_stdout(output):
            tool.cmd_finalize(Namespace(
                mod_xml=str(source_xml),
                work=str(work),
                output=str(translated_xml),
                clean=False,
                dry_run=False,
            ))
    except SystemExit as exc:
        translated_xml.unlink(missing_ok=True)
        if exc.code not in (0, None):
            raise PluginProjectError(output.getvalue().strip() or f"BMT finalize failed with exit code {exc.code}") from exc
    if not translated_xml.is_file():
        raise PluginProjectError("BMT finalize did not produce its verified EET output")
    package_path, translated_count = _translated_projection_package(tool, work, metadata, translated_xml)

    output_plugin = Path(output_path).expanduser().resolve()
    if output_plugin == source:
        raise PluginProjectError("output_path must be different from the source plugin")
    reserved_paths = {
        source,
        Path(str(metadata["projection_package_path"])).resolve(),
        Path(str(metadata["source_xml_path"])).resolve(),
        _meta_path(work).resolve(),
        (work / "orig_backup.xml").resolve(),
        (work / "manifest.json").resolve(),
        (work / "output_registry.json").resolve(),
        (work / "state" / "project.sqlite").resolve(),
    }
    if output_plugin in reserved_paths:
        raise PluginProjectError("output_path aliases a source or BMT project state file")
    output_tag = hashlib.sha256(str(output_plugin).encode("utf-8")).hexdigest()[:16]
    manifest_path = work / PLUGIN_STATE_REL / "output-manifests" / f"{output_plugin.name}.{output_tag}.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    configured_tables: list[dict[str, str]] = []
    output_by_kind: dict[str, str] = {}
    for item in localized_outputs or []:
        if not isinstance(item, dict):
            raise PluginProjectError("localized_outputs entries must be objects")
        kind = str(item.get("kind") or "").strip().casefold()
        out = str(item.get("output_path") or item.get("path") or "").strip()
        if kind not in {"strings", "dlstrings", "ilstrings"} or not out:
            raise PluginProjectError("each localized output needs kind and output_path")
        if kind in output_by_kind:
            raise PluginProjectError(f"duplicate localized output kind {kind}")
        output_by_kind[kind] = str(Path(out).expanduser().resolve())
    for table in metadata.get("localized_tables", []):
        kind = str(table.get("kind") or "")
        output = output_by_kind.get(kind)
        if not output:
            raise PluginProjectError(f"localized output path is required for {kind}")
        configured_tables.append({"kind": kind, "source_path": str(table["source_path"]), "output_path": output})
    if set(output_by_kind) != {item["kind"] for item in configured_tables}:
        raise PluginProjectError("localized output kinds do not match the extracted source tables")
    for output_table in output_by_kind.values():
        if Path(output_table).resolve() in reserved_paths:
            raise PluginProjectError("localized output path aliases a source or BMT project state file")

    reqs = [_request("apply", {
        "game": metadata["game"],
        "input_path": str(source),
        "package_path": str(package_path),
        "output_path": str(output_plugin),
        "manifest_path": str(manifest_path),
        **({"localized_tables": configured_tables} if configured_tables else {}),
    })]
    reqs.extend([
        _request("verify", {
            "game": metadata["game"],
            "input_path": str(output_plugin),
            "baseline_path": str(source),
            "package_path": str(package_path),
            **({"localized_tables": configured_tables} if configured_tables else {}),
        }),
        _request("diff", {
            "game": metadata["game"],
            "baseline_path": str(source),
            "output_path": str(output_plugin),
            "package_path": str(package_path),
            **({"localized_tables": configured_tables} if configured_tables else {}),
        }),
    ])
    apply_result, verify_result, diff_result = run_core_requests(binary, reqs)
    if verify_result.get("passed") is not True or diff_result.get("passed") is not True:
        raise PluginProjectError("plugin output failed exact expected-output verification")
    change_report = apply_result.get("change_report") if isinstance(apply_result.get("change_report"), dict) else {}
    try:
        bmt_manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise PluginProjectError(f"cannot read BMT manifest after finalization: {exc}") from exc
    partial_scope = bool(bmt_manifest.get("only_kinds")) if isinstance(bmt_manifest, dict) else False
    return {
        "ok": True,
        "output_path": str(output_plugin),
        "projection_package_path": str(package_path),
        "manifest_path": str(manifest_path),
        "translated_entries": translated_count,
        "changed_field_count": change_report.get("changed_field_count", 0),
        "localized_changed_field_count": change_report.get("localized_changed_field_count", 0),
        "output_sha256": apply_result.get("output_sha256"),
        "output_verified": verify_result.get("passed") is True and diff_result.get("passed") is True,
        "verification": {
            "passed": verify_result.get("passed"),
            "records_checked": verify_result.get("records_checked"),
            "subrecords_checked": verify_result.get("subrecords_checked"),
            "compressed_records_checked": verify_result.get("compressed_records_checked"),
            "validator": verify_result.get("validator"),
        },
        "diff": {
            "passed": diff_result.get("passed"),
            "matches_expected_output": diff_result.get("matches_expected_output"),
            "first_difference_offset": diff_result.get("first_difference_offset"),
            "output_byte_len": diff_result.get("output_byte_len"),
            "structure": diff_result.get("structure"),
        },
        "partial": partial_scope,
    }


def inspect_plugin(*, game: str, plugin_path: str | Path, core_binary: str | Path | None = None) -> dict[str, Any]:
    source = Path(plugin_path).expanduser().resolve()
    if not source.is_file():
        raise PluginProjectError(f"source plugin does not exist: {source}")
    binary = resolve_core_binary(core_binary)
    return run_core_requests(binary, [_request("inspect", {"game": core_game(game), "input_path": str(source)})])[0]


def verify_plugin(
    *,
    game: str,
    input_path: str | Path,
    baseline_path: str | Path | None = None,
    package_path: str | Path | None = None,
    localized_tables: list[dict[str, Any]] | None = None,
    core_binary: str | Path | None = None,
) -> dict[str, Any]:
    arguments: dict[str, Any] = {"game": core_game(game), "input_path": str(Path(input_path).expanduser().resolve())}
    if baseline_path:
        arguments["baseline_path"] = str(Path(baseline_path).expanduser().resolve())
    if package_path:
        arguments["package_path"] = str(Path(package_path).expanduser().resolve())
    tables = _normalized_output_tables(localized_tables)
    if tables:
        arguments["localized_tables"] = tables
    return run_core_requests(resolve_core_binary(core_binary), [_request("verify", arguments)])[0]


def diff_plugin(
    *,
    game: str,
    baseline_path: str | Path,
    output_path: str | Path,
    package_path: str | Path,
    localized_tables: list[dict[str, Any]] | None = None,
    core_binary: str | Path | None = None,
) -> dict[str, Any]:
    arguments: dict[str, Any] = {
        "game": core_game(game),
        "baseline_path": str(Path(baseline_path).expanduser().resolve()),
        "output_path": str(Path(output_path).expanduser().resolve()),
        "package_path": str(Path(package_path).expanduser().resolve()),
    }
    tables = _normalized_output_tables(localized_tables)
    if tables:
        arguments["localized_tables"] = tables
    return run_core_requests(resolve_core_binary(core_binary), [_request("diff", arguments)])[0]


def _signature_tuple(value: Any) -> tuple[int, ...]:
    if not isinstance(value, list) or len(value) != 4 or any(not isinstance(item, int) or not 0 <= item <= 255 for item in value):
        raise PluginProjectError("invalid four-byte signature in projection package")
    return tuple(value)


def _stable_entry_key(sidecar: dict[str, Any]) -> tuple[Any, ...]:
    record = sidecar.get("record")
    field = sidecar.get("field")
    if not isinstance(record, dict) or not isinstance(field, dict):
        raise PluginProjectError("projection sidecar has an invalid record or field locator")
    record_format = str(record.get("format") or "")
    signature = _signature_tuple(record.get("signature"))
    field_signature = _signature_tuple(field.get("signature"))
    occurrence = field.get("occurrence_index")
    if not isinstance(occurrence, int):
        raise PluginProjectError("projection sidecar has an invalid field occurrence")
    if record_format == "tes4":
        groups = record.get("group_path")
        if not isinstance(groups, list):
            raise PluginProjectError("TES4 locator has an invalid group path")
        group_key = tuple(
            (_signature_tuple(group.get("label")), group.get("group_type"))
            for group in groups
            if isinstance(group, dict)
        )
        if len(group_key) != len(groups):
            raise PluginProjectError("TES4 locator has an invalid group path entry")
        return (record_format, signature, record.get("form_id"), group_key, record.get("duplicate_ordinal"), field_signature, occurrence)
    if record_format == "tes3":
        semantic_id = record.get("semantic_id")
        if semantic_id is not None:
            if not isinstance(semantic_id, str) or not semantic_id:
                raise PluginProjectError("TES3 locator has an invalid semantic ID")
            return (record_format, signature, "semantic_id", semantic_id, field_signature, occurrence)
        ordinal = record.get("record_ordinal")
        if not isinstance(ordinal, int) or ordinal < 0:
            raise PluginProjectError("TES3 locator has an invalid record ordinal")
        return (record_format, signature, "record_ordinal", ordinal, field_signature, occurrence)
    raise PluginProjectError(f"unsupported record locator format: {record_format!r}")


def compare_projection_packages(old: dict[str, Any], new: dict[str, Any], *, sample_limit: int = 5) -> dict[str, Any]:
    def index(package: dict[str, Any]) -> dict[tuple[Any, ...], list[tuple[dict[str, Any], dict[str, Any]]]]:
        rows = package.get("rows")
        sidecar = package.get("sidecar")
        if not isinstance(rows, list) or not isinstance(sidecar, list) or len(rows) != len(sidecar):
            raise PluginProjectError("projection rows and sidecar are incomplete or misaligned")
        result: dict[tuple[Any, ...], list[tuple[dict[str, Any], dict[str, Any]]]] = {}
        for row, mapping in zip(rows, sidecar, strict=True):
            if not isinstance(row, dict) or not isinstance(mapping, dict) or row.get("entry_id") != mapping.get("entry_id"):
                raise PluginProjectError("projection row identity does not match its sidecar")
            result.setdefault(_stable_entry_key(mapping), []).append((row, mapping))
        return result

    old_index = index(old)
    new_index = index(new)
    all_keys = sorted(set(old_index) | set(new_index), key=repr)
    unchanged = changed = added = removed = ambiguous = ambiguous_entries = 0
    positional_unchanged = positional_changed = 0
    changed_samples: list[dict[str, Any]] = []
    added_samples: list[dict[str, Any]] = []
    removed_samples: list[dict[str, Any]] = []
    ambiguous_samples: list[dict[str, Any]] = []

    def sample(key: tuple[Any, ...], item: tuple[dict[str, Any], dict[str, Any]]) -> dict[str, Any]:
        row, sidecar = item
        record = sidecar["record"]
        return {
            "grup": row.get("grup", ""),
            "edid": row.get("edid", ""),
            "champ": row.get("champ", ""),
            "form_id": record.get("form_id"),
            "record_ordinal": record.get("record_ordinal"),
            "field_occurrence": sidecar["field"].get("occurrence_index"),
        }

    def context_signature(sidecar: dict[str, Any]) -> tuple[tuple[str, str, str, str], ...]:
        facts = sidecar.get("context", [])
        if not isinstance(facts, list):
            raise PluginProjectError("projection sidecar has an invalid context list")
        normalized: list[tuple[str, str, str, str]] = []
        for item in facts:
            if not isinstance(item, dict):
                raise PluginProjectError("projection sidecar has an invalid context fact")
            values = tuple(str(item.get(key) or "") for key in ("key", "value", "origin", "confidence"))
            if not values[0] or not values[1]:
                raise PluginProjectError("projection sidecar has an incomplete context fact")
            normalized.append(values)
        return tuple(sorted(normalized))

    for key in all_keys:
        before = old_index.get(key, [])
        after = new_index.get(key, [])
        if len(before) > 1 or len(after) > 1:
            ambiguous += 1
            ambiguous_entries += len(before) + len(after)
            if len(ambiguous_samples) < sample_limit:
                ambiguous_samples.append({
                    "before_count": len(before),
                    "after_count": len(after),
                    "sample": sample(key, (before or after)[0]),
                })
            continue
        if not before:
            added += 1
            if len(added_samples) < sample_limit:
                added_samples.append(sample(key, after[0]))
            continue
        if not after:
            removed += 1
            if len(removed_samples) < sample_limit:
                removed_samples.append(sample(key, before[0]))
            continue
        old_row, old_sidecar = before[0]
        new_row, new_sidecar = after[0]
        positional_only = record_basis(old_sidecar) == "record_ordinal" or record_basis(new_sidecar) == "record_ordinal"
        context_changed = context_signature(old_sidecar) != context_signature(new_sidecar)
        identical_source = (
            old_row.get("original") == new_row.get("original")
            and old_sidecar.get("source_bytes") == new_sidecar.get("source_bytes")
            and not context_changed
        )
        if positional_only:
            if identical_source:
                positional_unchanged += 1
            else:
                positional_changed += 1
                if len(changed_samples) < sample_limit:
                    changed_samples.append({
                        "before": sample(key, before[0]),
                        "after": sample(key, after[0]),
                        "match_confidence": "positional_review",
                        "context_changed": context_changed,
                    })
            continue
        if identical_source:
            unchanged += 1
        else:
            changed += 1
            if len(changed_samples) < sample_limit:
                changed_samples.append({
                    "before": sample(key, before[0]),
                    "after": sample(key, after[0]),
                    "match_confidence": "stable_identity",
                    "context_changed": context_changed,
                })
    return {
        "unchanged": unchanged,
        "changed": changed,
        "added": added,
        "removed": removed,
        "ambiguous": ambiguous,
        "ambiguous_entries": ambiguous_entries,
        "positional_unchanged": positional_unchanged,
        "positional_changed": positional_changed,
        "match_confidence": {
            "stable_identity": unchanged + changed,
            "positional_review": positional_unchanged + positional_changed,
            "ambiguous_keys": ambiguous,
        },
        "sample_limit": sample_limit,
        "changed_samples": changed_samples,
        "added_samples": added_samples,
        "removed_samples": removed_samples,
        "ambiguous_samples": ambiguous_samples,
    }


def record_basis(sidecar: dict[str, Any]) -> str:
    record = sidecar.get("record")
    if not isinstance(record, dict):
        raise PluginProjectError("projection sidecar has an invalid record locator")
    if record.get("format") == "tes3":
        return "semantic_id" if record.get("semantic_id") else "record_ordinal"
    return "form_id"


def _verify_update_snapshot(work: Path, metadata: dict[str, Any]) -> dict[str, Any]:
    package_path = Path(str(metadata.get("projection_package_path") or "")).resolve()
    source_xml = Path(str(metadata.get("source_xml_path") or "")).resolve()
    if not package_path.is_file() or sha256_file(package_path) != metadata.get("projection_package_sha256"):
        raise PluginProjectError("old projection package is missing or changed")
    if not source_xml.is_file() or sha256_file(source_xml) != metadata.get("source_xml_sha256"):
        raise PluginProjectError("old EET projection is missing or changed")
    manifest_path = work / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise PluginProjectError(f"cannot read old plugin project manifest {manifest_path}: {exc}") from exc
    binding = manifest.get("plugin_project") if isinstance(manifest, dict) else None
    if (
        not isinstance(binding, dict)
        or Path(str(binding.get("metadata_path") or "")).resolve() != _meta_path(work).resolve()
        or Path(str(manifest.get("mod_xml") or "")).resolve() != source_xml
        or manifest.get("source_xml_sha256") != metadata.get("source_xml_sha256")
        or binding.get("source_sha256") != metadata.get("source_sha256")
        or binding.get("projection_package_sha256") != metadata.get("projection_package_sha256")
        or binding.get("game") != metadata.get("game")
    ):
        raise PluginProjectError("old plugin metadata does not match its BMT manifest")
    return manifest


def _resolve_plugin_update_work_dir(
    work: Path,
    metadata: dict[str, Any],
    new_plugin: Path,
    new_hash: str,
    explicit: str | Path | None,
) -> Path:
    work = Path(work).expanduser().resolve()
    new_plugin = Path(new_plugin).expanduser().resolve()
    if explicit:
        return Path(explicit).expanduser().resolve()
    from translator.mod_update import logical_mod_stem

    previous_plugin_name = str(metadata.get("source_plugin_path") or "").strip()
    if not previous_plugin_name:
        raise PluginProjectError("old plugin metadata does not identify its source filename")
    previous_key = logical_mod_stem(previous_plugin_name)
    new_key = logical_mod_stem(new_plugin)
    if previous_key.casefold() != new_key.casefold():
        raise PluginProjectError(
            f"new plugin resolves to {new_key!r}, but the existing work belongs to {previous_key!r}; "
            "supply new_work_dir only when intentionally changing the mod identity"
        )

    base = work.parent / new_key
    index = 1
    while True:
        candidate = base if index == 1 else base.with_name(f"{base.name}_v{index}")
        index += 1
        if candidate.resolve() == work:
            continue
        if not candidate.exists():
            return candidate.resolve()
        existing = _read_plugin_meta(candidate)
        update = existing.get("update") if isinstance(existing, dict) else None
        if isinstance(update, dict) and (
            Path(str(update.get("previous_work") or "")).resolve() == work
            and update.get("previous_source_sha256") == metadata.get("source_sha256")
            and update.get("new_source_sha256") == new_hash
        ):
            return candidate.resolve()
        marker_path = candidate / PLUGIN_STATE_REL / "update-request.json"
        if marker_path.is_file():
            try:
                marker = json.loads(marker_path.read_text(encoding="utf-8"))
            except (OSError, ValueError, UnicodeError):
                marker = None
            if isinstance(marker, dict) and (
                Path(str(marker.get("previous_work") or "")).resolve() == work
                and marker.get("previous_source_sha256") == metadata.get("source_sha256")
                and marker.get("new_source_sha256") == new_hash
            ):
                return candidate.resolve()


def _prior_translated_projection(
    tool: Any,
    work: Path,
    metadata: dict[str, Any],
    destination: Path,
) -> tuple[Path, list[dict[str, Any]]]:
    from translator.mod_update import load_previous_work_snapshot

    manifest = _verify_update_snapshot(work, metadata)
    try:
        pending = tool._read_pending_review_entries(work)
    except (OSError, ValueError) as exc:
        raise PluginProjectError(f"cannot inspect old project's pending reviews: {exc}") from exc
    if pending:
        raise PluginProjectError(
            f"old project has {len(pending)} unresolved mandatory review item(s). Resolve them before updating the plugin."
        )
    try:
        saved_manifest, records, _snapshot = load_previous_work_snapshot(work)
    except ValueError as exc:
        raise PluginProjectError(str(exc)) from exc
    if saved_manifest.get("source_xml_sha256") != metadata.get("source_xml_sha256"):
        raise PluginProjectError("old BMT source hash does not match plugin project metadata")

    source_xml = Path(str(metadata["source_xml_path"]))
    source_rows = tool._parse_eet_xml(source_xml).findall("ESP")
    try:
        projection = json.loads(Path(str(metadata["projection_package_path"])).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise PluginProjectError(f"cannot read old projection package: {exc}") from exc
    rows = projection.get("rows") if isinstance(projection, dict) else None
    package = projection.get("package") if isinstance(projection, dict) else None
    entries = package.get("entries") if isinstance(package, dict) else None
    if not isinstance(rows, list) or not isinstance(entries, list) or len(rows) != len(entries):
        raise PluginProjectError("old projection row and translation-entry counts do not match")
    row_map = _load_xml_projection_row_map(metadata, len(rows))
    if any(isinstance(row.get("xml_index"), int) and row["xml_index"] >= len(source_rows) for row in row_map):
        raise PluginProjectError("old XML-to-plugin row map points outside the saved EET source")

    translations = {record.idx: record.translation for record in records if record.translation and record.translation.strip()}
    rejected: list[dict[str, Any]] = []
    for index, (project_row, entry, row_binding) in enumerate(zip(rows, entries, row_map, strict=True)):
        if not isinstance(project_row, dict) or not isinstance(entry, dict):
            raise PluginProjectError(f"invalid old projection mapping at row {index}")
        if entry.get("id") != project_row.get("entry_id"):
            raise PluginProjectError(f"old projection entry identity mismatch at row {index}")
        xml_index = row_binding.get("xml_index")
        candidate = str(translations.get(xml_index) or "").strip() if isinstance(xml_index, int) else ""
        if row_binding.get("match") != "exact_source":
            if candidate:
                rejected.append({
                    "index": index,
                    "xml_index": xml_index,
                    "entry_id": project_row.get("entry_id"),
                    "reason": "source_changed_or_unmatched",
                })
            candidate = ""
        elif isinstance(xml_index, int):
            source_row = source_rows[xml_index]
            expected = {
                "GRUP": project_row.get("grup", ""),
                "ID": project_row.get("id", ""),
                "CHAMP": project_row.get("champ", ""),
                "ORIGINAL": project_row.get("original", ""),
            }
            if any((source_row.findtext(name) or "") != str(value or "") for name, value in expected.items()):
                raise PluginProjectError(f"old projection mapping changed exact source data at row {index}")
        if candidate:
            errors, warnings = tool._validate_record_translation(source_row, candidate)
            if errors or warnings:
                rejected.append({"index": index, "entry_id": project_row.get("entry_id"), "errors": errors, "warnings": warnings})
                candidate = ""
        project_row["traduit"] = candidate
        entry["translation"] = candidate or None

    encoded = (json.dumps(projection, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(encoded)
    return destination, rejected


def _seed_remapped_xml(tool: Any, source_xml: Path, projection: dict[str, Any], destination: Path) -> list[dict[str, Any]]:
    rows = projection.get("rows") if isinstance(projection, dict) else None
    package = projection.get("package") if isinstance(projection, dict) else None
    entries = package.get("entries") if isinstance(package, dict) else None
    source_rows = tool._parse_eet_xml(source_xml).findall("ESP")
    if not isinstance(rows, list) or not isinstance(entries, list) or len(rows) != len(entries) or len(rows) != len(source_rows):
        raise PluginProjectError("new projection row counts do not match the extracted EET source")

    raw = source_xml.read_bytes()
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise PluginProjectError(f"new EET projection is not UTF-8: {source_xml}") from exc
    matches = list(re.finditer(r"[ \t]*<ESP>.*?</ESP>", text, flags=re.DOTALL))
    if len(matches) != len(rows):
        raise PluginProjectError(f"new EET block count does not match projection ({len(matches)} != {len(rows)})")

    rejected: list[dict[str, Any]] = []
    patched: list[tuple[int, str]] = []
    for index, (project_row, entry, source_row) in enumerate(zip(rows, entries, source_rows, strict=True)):
        if not isinstance(project_row, dict) or not isinstance(entry, dict) or entry.get("id") != project_row.get("entry_id"):
            raise PluginProjectError(f"new projection entry identity mismatch at row {index}")
        expected = {
            "GRUP": project_row.get("grup", ""),
            "ID": project_row.get("id", ""),
            "EDID": project_row.get("edid", ""),
            "CHAMP": project_row.get("champ", ""),
            "ORIGINAL": project_row.get("original", ""),
            "INDEX": str(project_row.get("index", "")),
            "IDSTEXTE": str(project_row.get("idstexte", "")),
        }
        if any((source_row.findtext(name) or "") != value for name, value in expected.items()):
            raise PluginProjectError(f"new projection mapping changed immutable source data at row {index}")
        row_translation = str(project_row.get("traduit") or "").strip()
        entry_translation = str(entry.get("translation") or "").strip()
        if row_translation and entry_translation and row_translation != entry_translation:
            raise PluginProjectError(f"new projection translation fields disagree at row {index}")
        translation = row_translation or entry_translation
        project_row["traduit"] = translation
        entry["translation"] = translation or None
        if not translation:
            continue
        errors, warnings = tool._validate_record_translation(source_row, translation)
        if errors or warnings:
            rejected.append({"index": index, "entry_id": project_row.get("entry_id"), "errors": errors, "warnings": warnings})
            project_row["traduit"] = ""
            entry["translation"] = None
            continue
        block = matches[index].group(0)
        translated_block, count = re.subn(
            r"<TRADUIT\b[^>]*/>|<TRADUIT\b[^>]*>.*?</TRADUIT>",
            lambda _match: f"<TRADUIT>{tool.escape_translation(translation)}</TRADUIT>",
            block,
            count=1,
            flags=re.DOTALL,
        )
        if count != 1:
            raise PluginProjectError(f"could not seed TRADUIT for projection row {index}")
        patched.append((index, translated_block))

    patch_by_index = dict(patched)
    parts: list[str] = []
    cursor = 0
    for index, match in enumerate(matches):
        parts.append(text[cursor:match.start()])
        parts.append(patch_by_index.get(index, match.group(0)))
        cursor = match.end()
    parts.append(text[cursor:])
    encoded = (b"\xef\xbb\xbf" if has_bom else b"") + "".join(parts).encode("utf-8")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(encoded)

    verified_rows = tool._parse_eet_xml(destination).findall("ESP")
    if len(verified_rows) != len(rows):
        raise PluginProjectError("seeded EET row count changed during serialization")
    for index, (project_row, verified) in enumerate(zip(rows, verified_rows, strict=True)):
        if (verified.findtext("TRADUIT") or "") != str(project_row.get("traduit") or ""):
            raise PluginProjectError(f"seeded EET translation mismatch at row {index}")
    return rejected


def _write_bytes_idempotent(path: Path, value: bytes) -> None:
    if path.is_file():
        if path.read_bytes() == value:
            return
        raise PluginProjectError(f"update artifact already exists with different contents: {path}")
    _write_bytes_no_replace(path, value)


def _plugin_remap_review_rows(
    remap_report: dict[str, Any],
    old_projection: dict[str, Any],
    new_projection: dict[str, Any],
) -> list[dict[str, Any]]:
    """Convert remap decisions with a translation candidate into BMT review rows."""
    old_package = old_projection.get("package") if isinstance(old_projection, dict) else None
    new_package = new_projection.get("package") if isinstance(new_projection, dict) else None
    old_entries = old_package.get("entries") if isinstance(old_package, dict) else None
    new_entries = new_package.get("entries") if isinstance(new_package, dict) else None
    old_rows = old_projection.get("rows") if isinstance(old_projection, dict) else None
    new_rows = new_projection.get("rows") if isinstance(new_projection, dict) else None
    if not all(isinstance(value, list) for value in (old_entries, new_entries, old_rows, new_rows)):
        raise PluginProjectError("remap projections have invalid entry lists")
    old_translations = {
        str(entry.get("id")): str(entry.get("translation") or "").strip()
        for entry in old_entries
        if isinstance(entry, dict) and entry.get("id")
    }
    new_index = {
        str(entry.get("id")): index
        for index, entry in enumerate(new_entries)
        if isinstance(entry, dict) and entry.get("id")
    }
    source_hash = str(remap_report.get("new_source_sha256") or "")
    remap_id = str((remap_report.get("history") or {}).get("remap_id") or "")
    reviews: dict[int, dict[str, Any]] = {}
    decisions = remap_report.get("decisions")
    if not isinstance(decisions, list):
        raise PluginProjectError("remap report has no decision list")
    for decision in decisions:
        if not isinstance(decision, dict) or decision.get("action") != "review":
            continue
        candidate = old_translations.get(str(decision.get("old_entry_id") or ""), "")
        if not candidate:
            continue
        targets = decision.get("candidate_new_entry_ids") or []
        if not targets and decision.get("new_entry_id"):
            targets = [decision["new_entry_id"]]
        for entry_id in targets:
            index = new_index.get(str(entry_id))
            if index is None or index >= len(new_rows) or not isinstance(new_rows[index], dict):
                continue
            row = new_rows[index]
            current = str(row.get("traduit") or "").strip()
            if current:
                continue
            item = reviews.get(index)
            if item is None:
                reviews[index] = {
                    "idx": index,
                    "status": "review",
                    "decision": "",
                    "translation": candidate,
                    "reason": f"plugin_update_remap:{decision.get('reason_code', 'review')} remap_id={remap_id}",
                    "source": "plugin_update_remap",
                    "source_xml_sha256": source_hash,
                    "entry_id": str(entry_id),
                    "old_entry_id": str(decision.get("old_entry_id") or ""),
                }
            elif item["translation"] != candidate:
                proposals = set(item.get("candidate_translations", []))
                proposals.update((item["translation"], candidate))
                item["translation"] = ""
                item["candidate_translations"] = sorted(proposals)
                item["reason"] += "; multiple old translations require an explicit choice"
    return [reviews[index] for index in sorted(reviews)]


def _merge_review_rows(path: Path, additions: list[dict[str, Any]]) -> None:
    if not additions:
        return
    rows: list[dict[str, Any]] = []
    if path.is_file():
        try:
            for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if line.strip():
                    value = json.loads(line)
                    if not isinstance(value, dict):
                        raise ValueError(f"line {line_number} is not an object")
                    rows.append(value)
        except (OSError, UnicodeError, ValueError) as exc:
            raise PluginProjectError(f"cannot preserve existing review log {path}: {exc}") from exc
    existing = {
        (int(row.get("idx", -1)), str(row.get("reason") or ""))
        for row in rows
        if str(row.get("idx", "")).lstrip("-").isdecimal()
    }
    for row in additions:
        key = (int(row["idx"]), str(row.get("reason") or ""))
        if key not in existing:
            rows.append(row)
            existing.add(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode("utf-8")
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def preview_plugin_update(
    *,
    work_dir: str | Path,
    new_plugin_path: str | Path,
    localized_tables: list[dict[str, Any]] | None = None,
    core_binary: str | Path | None = None,
) -> dict[str, Any]:
    work = Path(work_dir).expanduser().resolve()
    metadata = _read_plugin_meta(work)
    if metadata is None:
        raise PluginProjectError("work directory is not a plugin-backed BMT project")
    _verify_update_snapshot(work, metadata)
    new_source = Path(new_plugin_path).expanduser().resolve()
    if not new_source.is_file():
        raise PluginProjectError(f"new source plugin does not exist: {new_source}")
    binary = resolve_core_binary(core_binary or metadata.get("core_binary_path"))
    tables = _normalized_localized_tables(localized_tables)
    if localized_tables is None and metadata.get("localized_tables"):
        tables = _normalized_localized_tables(metadata["localized_tables"])
    manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
    args: dict[str, Any] = {
        "game": metadata["game"],
        "input_path": str(new_source),
        "encoding": metadata["encoding"],
    }
    only = manifest.get("only_kinds") if isinstance(manifest, dict) else None
    if only:
        args["only"] = only
    if tables:
        args["localized_tables"] = tables
    with tempfile.TemporaryDirectory(prefix="bmt-plugin-preview-") as temporary:
        target = Path(temporary)
        package_path = target / "projection.json"
        xml_path = target / "source.xml"
        args.update({"package_path": str(package_path), "xml_path": str(xml_path)})
        extracted = run_core_requests(binary, [_request("extract", args)])[0]
        if extracted.get("extraction_complete") is not True:
            raise PluginProjectError("new plugin extraction is incomplete; update preview cannot claim a complete diff")
        old_package = json.loads(Path(str(metadata["projection_package_path"])).read_text(encoding="utf-8"))
        new_package = json.loads(package_path.read_text(encoding="utf-8"))
        changes = compare_projection_packages(old_package, new_package)
    new_hash = sha256_file(new_source)
    return {
        "ok": True,
        "source_sha256": metadata["source_sha256"],
        "new_source_sha256": new_hash,
        "game": metadata["game"],
        "changes": changes,
        "translation_carryover": "not_performed",
        "requires_new_project": new_hash != metadata["source_sha256"],
    }


def apply_plugin_update(
    tool: Any,
    *,
    work_dir: str | Path,
    new_plugin_path: str | Path,
    new_work_dir: str | Path | None = None,
    localized_tables: list[dict[str, Any]] | None = None,
    core_binary: str | Path | None = None,
) -> dict[str, Any]:
    from translator.mod_update import logical_mod_stem

    work = Path(work_dir).expanduser().resolve()
    metadata = _read_plugin_meta(work)
    if metadata is None:
        raise PluginProjectError("work directory is not a plugin-backed BMT project")
    old_manifest = _verify_update_snapshot(work, metadata)
    new_source = Path(new_plugin_path).expanduser().resolve()
    if not new_source.is_file():
        raise PluginProjectError(f"new source plugin does not exist: {new_source}")
    new_hash = sha256_file(new_source)
    if new_hash == metadata.get("source_sha256"):
        raise PluginProjectError("new plugin has the same source hash as the current project")
    target = _resolve_plugin_update_work_dir(work, metadata, new_source, new_hash, new_work_dir)
    if target == work or work in target.parents or target in work.parents:
        raise PluginProjectError("new work directory must be separate from the existing plugin project")

    existing_metadata = _read_plugin_meta(target) if target.exists() else None
    if existing_metadata is not None:
        update = existing_metadata.get("update")
        expected = {
            "previous_work": str(work),
            "previous_source_sha256": str(metadata.get("source_sha256") or ""),
            "new_source_sha256": new_hash,
        }
        if not isinstance(update, dict) or any(update.get(key) != value for key, value in expected.items()):
            raise PluginProjectError(f"new work directory already belongs to another project or update: {target}")
        assert_plugin_source_current(target)
        report_path = target / "plugin-update-report.json"
        report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}
        return {
            "ok": True,
            "action": "resumed",
            "work": str(target),
            "previous_work": str(work),
            "source_sha256": new_hash,
            "report_path": str(report_path),
            "remap_report_path": str(update.get("remap_report_path") or ""),
            "history_path": str(update.get("history_path") or ""),
            "counts": report.get("counts", {}),
        }

    binary = resolve_core_binary(core_binary or metadata.get("core_binary_path"))
    tables = (
        _normalized_localized_tables(metadata.get("localized_tables"))
        if localized_tables is None
        else _normalized_localized_tables(localized_tables)
    )
    only = old_manifest.get("only_kinds") if isinstance(old_manifest, dict) else None
    if only is not None and (not isinstance(only, list) or any(not isinstance(value, str) for value in only)):
        raise PluginProjectError("old BMT manifest has an invalid translation scope")
    request_marker = {
        "schema_version": 1,
        "game": str(metadata.get("game") or ""),
        "logical_mod_key": logical_mod_stem(new_source),
        "previous_work": str(work),
        "previous_source_sha256": str(metadata.get("source_sha256") or ""),
        "new_plugin_path": str(new_source),
        "new_source_sha256": new_hash,
    }

    with tempfile.TemporaryDirectory(prefix="bmt-plugin-update-") as temporary:
        scratch = Path(temporary)
        old_translated_path = scratch / "old-translated-projection.json"
        _, old_rejected = _prior_translated_projection(tool, work, metadata, old_translated_path)
        raw_package_path = scratch / "new-source-projection.json"
        raw_xml_path = scratch / "new-source.xml"
        extract_args: dict[str, Any] = {
            "game": metadata["game"],
            "input_path": str(new_source),
            "package_path": str(raw_package_path),
            "xml_path": str(raw_xml_path),
            "encoding": metadata["encoding"],
        }
        if only:
            extract_args["only"] = only
        if tables:
            extract_args["localized_tables"] = tables
        extracted = run_core_requests(binary, [_request("extract", extract_args)])[0]
        if extracted.get("extraction_complete") is not True:
            raise PluginProjectError("new plugin extraction is incomplete; update was not created")

        staged_package_path = scratch / "projection-remapped.json"
        staged_report_path = scratch / "remap-report.json"
        staged_history_path = scratch / "remap-history.jsonl"
        remap_args: dict[str, Any] = {
            "game": metadata["game"],
            "new_input_path": str(new_source),
            "old_package_path": str(old_translated_path),
            "new_package_path": str(staged_package_path),
            "report_path": str(staged_report_path),
            "history_path": str(staged_history_path),
            "encoding": metadata["encoding"],
        }
        if only:
            remap_args["only"] = only
        if tables:
            remap_args["localized_tables"] = tables
        remap_result = run_core_requests(binary, [_request("remap", remap_args)])[0]
        if sha256_file(new_source) != new_hash:
            raise PluginProjectError("new plugin changed while update remap was running")
        try:
            projection = json.loads(staged_package_path.read_text(encoding="utf-8"))
            remap_report = json.loads(staged_report_path.read_text(encoding="utf-8"))
            old_projection = json.loads(old_translated_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError) as exc:
            raise PluginProjectError(f"cannot read remap output: {exc}") from exc

        target_xml_name = f"source-remapped-{new_hash[:12]}.xml"
        staged_seed_xml_path = scratch / target_xml_name
        validation_rejected = _seed_remapped_xml(tool, raw_xml_path, projection, staged_seed_xml_path)
        remap_reviews = _plugin_remap_review_rows(remap_report, old_projection, projection)
        package_bytes = (json.dumps(projection, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        staged_package_path.write_bytes(package_bytes)
        seed_xml_bytes = staged_seed_xml_path.read_bytes()
        report_bytes = staged_report_path.read_bytes()
        history_bytes = staged_history_path.read_bytes() if staged_history_path.is_file() else b""

        if sha256_file(new_source) != new_hash:
            raise PluginProjectError("new plugin changed before the new work revision was created")

        package_dir = target / PLUGIN_STATE_REL
        if target.exists():
            marker_path = package_dir / "update-request.json"
            if not marker_path.is_file():
                if any(target.iterdir()):
                    raise PluginProjectError(f"new work directory already exists and is not an update project: {target}")
        else:
            target.mkdir(parents=True, exist_ok=False)
        package_dir.mkdir(parents=True, exist_ok=True)
        package_path = package_dir / f"projection-remapped-{new_hash[:12]}.json"
        remap_report_path = package_dir / f"remap-report-{new_hash[:12]}.json"
        history_path = package_dir / "remap-history.jsonl"
        seed_xml_path = package_dir / target_xml_name
        _write_json_atomic(package_dir / "update-request.json", request_marker)
        _write_bytes_idempotent(package_path, package_bytes)
        _write_bytes_idempotent(remap_report_path, report_bytes)
        if history_bytes:
            _write_bytes_idempotent(history_path, history_bytes)
        _write_bytes_idempotent(seed_xml_path, seed_xml_bytes)

        from argparse import Namespace
        from contextlib import redirect_stdout
        from io import StringIO

        output = StringIO()
        try:
            with redirect_stdout(output):
                tool.cmd_start(Namespace(mod_xml=str(seed_xml_path), work=str(target), only=",".join(only) if only else None))
        except SystemExit as exc:
            if exc.code not in (0, None):
                raise PluginProjectError(output.getvalue().strip() or f"BMT could not prepare the new work revision ({exc.code})") from exc

        _merge_review_rows(target / "reports" / "review.jsonl", remap_reviews)

        new_rows = tool._parse_eet_xml(seed_xml_path).findall("ESP")
        try:
            with redirect_stdout(StringIO()):
                glossary_decisions = tool._carry_glossary_decisions(work, target, new_rows)
                tool.cmd_update_glossary(Namespace(work=str(target), indices=None))
        except SystemExit as exc:
            raise PluginProjectError(f"could not update the new revision glossary: {exc}") from exc

        counts = remap_report.get("counts") if isinstance(remap_report, dict) else None
        if not isinstance(counts, dict):
            counts = remap_result.get("counts") if isinstance(remap_result.get("counts"), dict) else {}
        seeded_count = sum(bool(str(row.get("traduit") or "").strip()) for row in projection.get("rows", []))
        update_report = {
            "schema_version": 1,
            "previous_work": str(work),
            "work": str(target),
            "old_source_sha256": metadata.get("source_sha256"),
            "new_source_sha256": new_hash,
            "remap_id": remap_result.get("remap_id"),
            "counts": counts,
            "seeded_translations": seeded_count,
            "old_translation_validation_rejected": old_rejected,
            "new_translation_validation_rejected": validation_rejected,
            "manual_review_count": len(remap_reviews),
            "manual_review_indices": [row["idx"] for row in remap_reviews],
            "glossary_decisions": glossary_decisions,
            "remap_report_path": str(remap_report_path),
            "history_path": str(history_path),
        }
        update_report_path = target / "plugin-update-report.json"
        _write_json_atomic(update_report_path, update_report)
        new_metadata = _build_metadata(
            source=new_source,
            source_hash=new_hash,
            game_name=str(metadata["game"]),
            package_path=package_path,
            xml_path=seed_xml_path,
            encoding=str(metadata["encoding"]),
            table_sources=tables,
            binary=binary,
        )
        new_metadata["update"] = {
            "previous_work": str(work),
            "previous_source_sha256": str(metadata.get("source_sha256") or ""),
            "new_source_sha256": new_hash,
            "remap_id": remap_result.get("remap_id"),
            "report_path": str(update_report_path),
            "remap_report_path": str(remap_report_path),
            "history_path": str(history_path),
        }
        _write_json_atomic(_meta_path(target), new_metadata)
        _bind_manifest(tool, target, new_metadata)

    return {
        "ok": True,
        "action": "created",
        "work": str(target),
        "previous_work": str(work),
        "source_sha256": new_hash,
        "report_path": str(target / "plugin-update-report.json"),
        "remap_report_path": str(target / PLUGIN_STATE_REL / f"remap-report-{new_hash[:12]}.json"),
        "history_path": str(target / PLUGIN_STATE_REL / "remap-history.jsonl"),
        "counts": counts,
        "seeded_translations": seeded_count,
        "glossary_decisions": glossary_decisions,
    }


def _normalized_output_tables(values: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in values or []:
        if not isinstance(item, dict):
            raise PluginProjectError("localized_tables entries must be objects")
        kind = str(item.get("kind") or "").strip().casefold()
        source = str(item.get("source_path") or "").strip()
        output = str(item.get("output_path") or "").strip()
        if kind not in {"strings", "dlstrings", "ilstrings"} or not source or not output:
            raise PluginProjectError("each localized table needs kind, source_path, and output_path")
        if kind in seen:
            raise PluginProjectError(f"duplicate localized table kind {kind}")
        seen.add(kind)
        source_path = Path(source).expanduser().resolve()
        output_path = Path(output).expanduser().resolve()
        if not source_path.is_file():
            raise PluginProjectError(f"localized source table does not exist: {source_path}")
        result.append({"kind": kind, "source_path": str(source_path), "output_path": str(output_path)})
    return result
