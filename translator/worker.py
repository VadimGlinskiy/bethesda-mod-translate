"""Persistent JSON Lines (UTF-8) worker for bethesda-mod-translate (WM-03).

Run:
    python bethesda_translate.py worker --stdio
    bethesda-translate.exe worker --stdio
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, TextIO

from translator.cache import BoundedLruCache, CacheKey, file_stat_sig
from translator.game_profiles import scoped_game_profile
from translator.scope_filter import (
    ScopeError,
    build_scope_summary,
    narrow_scope,
    normalize_only_scope,
    validate_scope_prepared,
)
from translator.service import ProjectService, _read_manifest_ro, inspect_project
from translator.state import ProjectState
from translator.tok_extra_helpers import NegativeLookupCache
from translator.tok_helpers import compute_ruleset_id
from translator.tok_p1_helpers import compact_submit_ack

PROTOCOL_VERSION = "1.0"
MAX_LINE_BYTES = 8 * 1024 * 1024
CAPABILITIES = (
    "engine.info",
    "health",
    "project.inspect",
    "project.discover",
    "project.open",
    "project.start",
    "project.close",
    "progress",
    "doctor",
    "estimate",
    "update.preview",
    "update.apply",
    "glossary.lookup",
    "glossary.review",
    "review.items",
    "verify.output",
    "repair.stale_temp",
    "task.next",
    "task.submit",
    "operation.status",
    "finalize",
    "plugin.inspect",
    "plugin.start",
    "plugin.migrate.xml",
    "plugin.finalize",
    "plugin.verify",
    "plugin.diff",
    "plugin.update.preview",
    "plugin.update.apply",
    "session.pause",
    "session.resume",
    "session.cancel",
)


class WorkerError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class WorkerServer:
    """Single-PID persistent JSONL server wrapping ProjectService and in-process engine."""

    def __init__(
        self,
        *,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
        stderr: TextIO | None = None,
        profiles: dict[str, Any] | None = None,
    ) -> None:
        self.stdin = stdin if stdin is not None else sys.stdin
        self.stdout = stdout if stdout is not None else sys.stdout
        self.stderr = stderr if stderr is not None else sys.stderr
        self.profiles = profiles or {}
        self.service = ProjectService()
        self.cache = BoundedLruCache(max_entries=256)
        self.neg_bdd_cache = NegativeLookupCache(max_entries=512)
        self.pause_event = threading.Event()
        self.cancel_event = threading.Event()
        self.started_at = time.time()
        self._out_lock = threading.Lock()
        self._plugin_core_client = None
        self._fault_hook = None  # optional callable(stage: str) for crash-recovery tests (BMT-10)
        self._handlers = {
            "engine.info": self._engine_info,
            "health": self._health,
            "project.inspect": self._project_inspect,
            "project.discover": self._project_discover,
            "project.open": self._project_open,
            "project.start": self._project_start,
            "project.close": self._project_close,
            "progress": self._progress,
            "doctor": self._doctor,
            "estimate": self._estimate,
            "update.preview": self._update_preview,
            "update.apply": self._update_apply,
            "glossary.lookup": self._glossary_lookup,
            "glossary.review": self._glossary_review,
            "review.items": self._review_items,
            "verify.output": self._verify_output,
            "repair.stale_temp": self._repair_stale_temp,
            "task.next": self._task_next,
            "task.submit": self._task_submit,
            "operation.status": self._operation_status,
            "finalize": self._finalize,
            "plugin.inspect": self._plugin_inspect,
            "plugin.start": self._plugin_start,
            "plugin.migrate.xml": self._plugin_migrate_xml,
            "plugin.finalize": self._plugin_finalize,
            "plugin.verify": self._plugin_verify,
            "plugin.diff": self._plugin_diff,
            "plugin.update.preview": self._plugin_update_preview,
            "plugin.update.apply": self._plugin_update_apply,
            "session.pause": self._session_pause,
            "session.resume": self._session_resume,
            "session.cancel": self._session_cancel,
        }

    def _emit(self, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, ensure_ascii=False)
        with self._out_lock:
            self.stdout.write(line + "\n")
            self.stdout.flush()

    def _require_project(self) -> Any:
        if self.service.active is None or not self.service.active.active:
            raise WorkerError("bad_request", "no active project; call project.open first")
        return self.service.active

    def _engine_info(self, params: dict[str, Any]) -> dict[str, Any]:
        req_proto = str(params.get("protocol_version") or PROTOCOL_VERSION)
        if req_proto.split(".")[0] != PROTOCOL_VERSION.split(".")[0]:
            raise WorkerError("incompatible_version", f"unsupported protocol_version: {req_proto}")
        work_root = self._default_work_root()
        existing_works = (
            sorted(p.name for p in work_root.iterdir() if p.is_dir() and ((p / "manifest.json").is_file() or (p / "state" / "project.sqlite").is_file()))
            if work_root.is_dir()
            else []
        )
        from translator.setup.paths_registry import inspect_shared_paths

        return {
            "protocol_version": PROTOCOL_VERSION,
            "engine": "bethesda-mod-translate",
            "mode": "unified-in-process",
            "pid": os.getpid(),
            "games": sorted((self.profiles.get("games") or {}).keys()),
            "default_work_dir": str(work_root),
            "existing_work_projects": existing_works,
            "shared_paths": inspect_shared_paths(),
            "capabilities": list(CAPABILITIES),
        }

    @staticmethod
    def _default_work_root() -> Path:
        root = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
        if root.name == "bethesda-translate" and root.parent.name == "dist":
            root = root.parents[1]
        return root / "work"

    def _health(self, _params: dict[str, Any]) -> dict[str, Any]:
        active = self.service.active
        return {
            "status": "ok",
            "pid": os.getpid(),
            "uptime_s": round(time.time() - self.started_at, 2),
            "paused": self.pause_event.is_set(),
            "cancelled": self.cancel_event.is_set(),
            "has_project": active is not None and active.active,
            "generation": active.generation if active is not None else 0,
            "cache": self.cache.stats(),
        }

    def _project_inspect(self, params: dict[str, Any]) -> dict[str, Any]:
        wd = str(params.get("work_dir") or "").strip()
        if not wd:
            raise WorkerError("bad_request", "work_dir is required")
        return inspect_project(
            wd,
            xml_path=params.get("xml_path") or None,
            game=str(params.get("game") or ""),
        )

    def _project_discover(self, params: dict[str, Any]) -> dict[str, Any]:
        from translator.work_revision import discover_latest_work_revision

        source_path = str(params.get("source_path") or "").strip()
        source_kind = str(params.get("source_kind") or "").strip()
        game = str(params.get("game") or "").strip()
        work_root = str(params.get("work_root") or "").strip() or self._default_work_root()
        if not source_path or not source_kind or not game:
            raise WorkerError("bad_request", "source_path, source_kind, and game are required")
        try:
            return discover_latest_work_revision(
                work_root,
                source_path,
                game=game,
                source_kind=source_kind,
            )
        except ValueError as exc:
            raise WorkerError("bad_request", str(exc)) from exc

    def _project_open(self, params: dict[str, Any]) -> dict[str, Any]:
        wd = str(params.get("work_dir") or "").strip()
        if not wd:
            raise WorkerError("bad_request", "work_dir is required")
        try:
            sess = self.service.open_project(
                wd,
                xml_path=params.get("xml_path") or None,
                game=str(params.get("game") or ""),
                read_only=bool(params.get("read_only", True)),
                only=params.get("only"),
                only_present="only" in params,
            )
        except ScopeError as exc:
            raise WorkerError(exc.code, exc.message) from exc
        except ValueError as exc:
            raise WorkerError("conflict", str(exc)) from exc
        self.cache.clear()
        self.cancel_event.clear()
        self.pause_event.clear()
        return {"session": sess.to_dict(), "project": sess.metadata}

    def _project_close(self, _params: dict[str, Any]) -> dict[str, Any]:
        self.cache.clear()
        self.service.close_project()
        return {"closed": True}

    def _progress(self, params: dict[str, Any]) -> dict[str, Any]:
        sess = self._require_project()
        call_scope = None
        if "only" in params:
            try:
                call_scope = normalize_only_scope(params.get("only"), present=True)
                eff_scope = narrow_scope(sess.only_scope, call_scope)
                manifest, _ = _read_manifest_ro(sess.work_dir)
                validate_scope_prepared(manifest, eff_scope)
            except ScopeError as exc:
                raise WorkerError(exc.code, exc.message) from exc
        else:
            eff_scope = sess.only_scope
        key = CacheKey(
            game=sess.game,
            project_id=sess.project_id,
            xml_sha256=sess.source_xml_sha256,
            kind="progress",
            subkey="inspect",
            glossary_sig=file_stat_sig(sess.work_dir / "state" / "glossary_decisions.json"),
            sqlite_sig=file_stat_sig(sess.work_dir / "state" / "project.sqlite"),
            bdd_sig=file_stat_sig(os.environ.get("BMT_DB_PATH", "")),
        )
        info = self.cache.get(key)
        if info is None:
            info = inspect_project(sess.work_dir, game=sess.game)
            self.cache.set(key, info)
        out = {"session": sess.to_dict(), "progress": info}
        if eff_scope is not None:
            out["scope"] = build_scope_summary(
                info.get("categories"),
                requested=call_scope if call_scope is not None else sess.only_scope,
                effective=eff_scope,
            )
        return out

    def _doctor(self, params: dict[str, Any]) -> dict[str, Any]:
        game = str(params.get("game") or "")
        games_cfg = self.profiles.get("games") or {}
        checks: dict[str, Any] = {
            "pid": os.getpid(),
            "protocol_version": PROTOCOL_VERSION,
            "source_of_truth": {
                "translations_and_queue": "state/project.sqlite",
                "worker_operations": "state/project.sqlite#worker_ops",
                "output_chunks": "out/*.json",
                "glossary_decisions": "state/glossary_decisions.json",
                # Legacy JSON ledger is migrated into the worker_ops table (BMT-09);
                # it stays only as migration input / no-SQLite fallback, never authoritative.
                "worker_operations_legacy": "state/worker_ops.json (legacy; migration/fallback only)",
                "project_manifest": "manifest.json",
            },
        }
        if game and game in games_cfg:
            bdd = Path(games_cfg[game]["bdd_path"])
            checks["game"] = game
            checks["bdd_exists"] = bdd.is_file()
        else:
            checks["bdd_ready_count"] = sum(1 for m in games_cfg.values() if Path(m["bdd_path"]).is_file())
        if self.service.active is not None and self.service.active.active:
            wd = self.service.active.work_dir
            stale_tmps = sorted(p.relative_to(wd).as_posix() for p in wd.rglob("*.tmp") if p.is_file())
            checks["work_dir"] = str(wd)
            checks["stale_tmp_files"] = stale_tmps
        return checks

    def _repair_stale_temp(self, params: dict[str, Any]) -> dict[str, Any]:
        """Explicit opt-in removal of interrupted *.tmp files only (WM-06.01)."""
        sess = self._require_project()
        if sess.read_only:
            raise WorkerError("conflict", "project is opened read_only")
        dry_run = bool(params.get("dry_run", True))
        wd = sess.work_dir
        removed: list[str] = []
        for p in sorted(wd.rglob("*.tmp")):
            if not p.is_file():
                continue
            rel = p.relative_to(wd).as_posix()
            if not dry_run:
                p.unlink(missing_ok=True)
            removed.append(rel)
        return {"dry_run": dry_run, "removed": removed, "count": len(removed)}

    def _check_generation(self, params: dict[str, Any], sess: Any) -> None:
        exp_gen = params.get("expected_generation")
        if exp_gen is not None:
            try:
                exp_gen_int = int(exp_gen)
            except (TypeError, ValueError) as exc:
                raise WorkerError("bad_request", f"invalid expected_generation: {exp_gen}") from exc
            if exp_gen_int != sess.generation:
                raise WorkerError("conflict", f"stale generation: expected={exp_gen_int} active={sess.generation}")
        exp_pid = str(params.get("expected_project_id") or "").strip()
        if exp_pid and sess.project_id and exp_pid != sess.project_id:
            raise WorkerError("conflict", f"project_id mismatch: expected={exp_pid} active={sess.project_id}")

    def _invoke_cli_for_game(self, target_profile: Any, sub_args: list[str]) -> dict[str, Any]:
        import io
        from contextlib import redirect_stdout
        from translator import eet_tool_impl

        buf = io.StringIO()
        old_argv = sys.argv
        with scoped_game_profile(target_profile, profiles=self.profiles or None) as prof:
            try:
                sys.argv = [f"bethesda-translate --game {prof.game_id}", *sub_args]
                with redirect_stdout(buf):
                    rc = int(eet_tool_impl.main() or 0)
            except SystemExit as exc:
                rc = int(exc.code) if isinstance(exc.code, int) else 1
            finally:
                sys.argv = old_argv
        raw = buf.getvalue().strip()
        try:
            parsed = json.loads(raw) if raw else {}
        except ValueError:
            parsed = {"raw": raw}
        return {"returncode": rc, "data": parsed}

    def _invoke_cli(self, sub_args: list[str]) -> dict[str, Any]:
        sess = self._require_project()
        if not sess.game:
            raise WorkerError("bad_request", "GAME_PROFILE_MISSING: active session has no resolved game profile")
        target_profile = sess.profile if sess.profile is not None else sess.game
        return self._invoke_cli_for_game(target_profile, sub_args)

    def _project_start(self, params: dict[str, Any]) -> dict[str, Any]:
        """Prepare/start a new or existing project via CLI start and open it rw."""
        raw_game = str(params.get("game") or "").strip()
        if not raw_game:
            raise WorkerError("bad_request", "game is required")
        wd = str(params.get("work_dir") or "").strip()
        xml_path = str(params.get("xml_path") or "").strip()
        if not wd:
            raise WorkerError("bad_request", "work_dir is required")
        args = ["start"]
        if xml_path:
            args.append(xml_path)
        args.extend(["--work", wd])
        only = params.get("only")
        if isinstance(only, list) and only:
            vals = [str(item).strip() for item in only if str(item).strip()]
            if vals:
                args.extend(["--only", ",".join(vals)])
        elif isinstance(only, str) and only.strip():
            args.extend(["--only", only.strip()])
        res = self._invoke_cli_for_game(raw_game, args)
        if res["returncode"] != 0:
            return res
        sess = self.service.open_project(wd, xml_path=xml_path or None, game=raw_game, read_only=bool(params.get("read_only", False)))
        self.cache.clear()
        self.cancel_event.clear()
        self.pause_event.clear()
        return {**res, "session": sess.to_dict()}

    @staticmethod
    def _plugin_json_arg(value: Any, label: str) -> tuple[str | None, Path | None]:
        if value is None:
            return None, None
        if not isinstance(value, list) or len(value) > 3 or any(not isinstance(item, dict) for item in value):
            raise WorkerError("bad_request", f"{label} must be an array of at most three objects")
        import tempfile
        path = Path(tempfile.gettempdir()) / f"bmt-{label}-{os.getpid()}-{time.time_ns()}.json"
        try:
            path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            raise WorkerError("internal_error", f"cannot stage {label}: {exc}") from exc
        return str(path), path

    @staticmethod
    def _remove_plugin_json_arg(path: Path | None) -> None:
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    def _plugin_inspect(self, params: dict[str, Any]) -> dict[str, Any]:
        game = str(params.get("game") or "").strip()
        plugin_path = str(params.get("plugin_path") or "").strip()
        if not game or not plugin_path:
            raise WorkerError("bad_request", "game and plugin_path are required")
        with self._plugin_core_context():
            result = self._invoke_cli_for_game(game, ["plugin-inspect", game, plugin_path])
        if result["returncode"] != 0:
            raise WorkerError("plugin_error", str(result.get("data", {}).get("error") or result))
        return result["data"]

    def _plugin_start(self, params: dict[str, Any]) -> dict[str, Any]:
        game = str(params.get("game") or "").strip()
        plugin_path = str(params.get("plugin_path") or "").strip()
        work_dir = str(params.get("work_dir") or "").strip()
        encoding = str(params.get("encoding") or "").strip()
        if not game or not plugin_path or not work_dir or not encoding:
            raise WorkerError("bad_request", "game, plugin_path, work_dir, and explicit encoding are required")
        args = ["plugin-start", game, plugin_path, "--work", work_dir, "--encoding", encoding]
        only = params.get("only")
        if isinstance(only, list):
            only = ",".join(str(item).strip() for item in only if str(item).strip())
        if isinstance(only, str) and only.strip():
            args.extend(["--only", only.strip()])
        staged_path: Path | None = None
        tables_arg, staged_path = self._plugin_json_arg(params.get("localized_tables"), "localized-tables")
        if tables_arg:
            args.extend(["--localized-tables-json", tables_arg])
        try:
            with self._plugin_core_context():
                result = self._invoke_cli_for_game(game, args)
        finally:
            self._remove_plugin_json_arg(staged_path)
        if result["returncode"] != 0:
            raise WorkerError("plugin_error", str(result.get("data", {}).get("error") or result))
        from translator.plugin_project import _read_plugin_meta
        metadata = _read_plugin_meta(Path(work_dir).resolve())
        if not metadata:
            raise WorkerError("internal_error", "plugin-start returned without project metadata")
        sess = self.service.open_project(
            work_dir,
            xml_path=str(metadata["source_xml_path"]),
            game=game,
            read_only=bool(params.get("read_only", False)),
        )
        self.cache.clear()
        self.cancel_event.clear()
        self.pause_event.clear()
        return {**result["data"], "session": sess.to_dict()}

    def _plugin_finalize(self, params: dict[str, Any]) -> dict[str, Any]:
        sess = self._require_project()
        output_path = str(params.get("output_path") or "").strip()
        if not output_path:
            raise WorkerError("bad_request", "output_path is required")
        staged_path: Path | None = None
        tables_arg, staged_path = self._plugin_json_arg(params.get("localized_outputs"), "localized-outputs")
        args = ["plugin-finalize", "--work", str(sess.work_dir), "--output", output_path]
        if tables_arg:
            args.extend(["--localized-outputs-json", tables_arg])
        try:
            with self._plugin_core_context(sess.work_dir):
                result = self._invoke_cli(args)
        finally:
            self._remove_plugin_json_arg(staged_path)
        if result["returncode"] != 0:
            raise WorkerError("plugin_error", str(result.get("data", {}).get("error") or result))
        return result["data"]

    def _plugin_migrate_xml(self, params: dict[str, Any]) -> dict[str, Any]:
        game = str(params.get("game") or "").strip()
        plugin_path = str(params.get("plugin_path") or "").strip()
        work_dir = str(params.get("work_dir") or "").strip()
        encoding = str(params.get("encoding") or "").strip()
        if not game or not plugin_path or not work_dir or not encoding:
            raise WorkerError("bad_request", "game, plugin_path, work_dir, and encoding are required")
        args = ["plugin-migrate-xml", game, plugin_path, "--work", work_dir, "--encoding", encoding]
        staged_path: Path | None = None
        tables_arg, staged_path = self._plugin_json_arg(params.get("localized_tables"), "localized-migrate")
        if tables_arg:
            args.extend(["--localized-tables-json", tables_arg])
        try:
            with self._plugin_core_context(Path(work_dir)):
                result = self._invoke_cli(args)
        finally:
            self._remove_plugin_json_arg(staged_path)
        if result["returncode"] != 0:
            raise WorkerError("plugin_error", str(result.get("data", {}).get("error") or result))
        return result["data"]

    def _plugin_verify(self, params: dict[str, Any]) -> dict[str, Any]:
        game = str(params.get("game") or (self.service.active.game if self.service.active else "")).strip()
        plugin_path = str(params.get("plugin_path") or "").strip()
        if not game or not plugin_path:
            raise WorkerError("bad_request", "game and plugin_path are required")
        args = ["plugin-verify", game, plugin_path]
        for key, option in (("baseline_path", "--baseline"), ("package_path", "--package")):
            if params.get(key):
                args.extend([option, str(params[key])])
        staged_path: Path | None = None
        tables_arg, staged_path = self._plugin_json_arg(params.get("localized_tables"), "localized-verify")
        if tables_arg:
            args.extend(["--localized-tables-json", tables_arg])
        try:
            with self._plugin_core_context():
                result = self._invoke_cli_for_game(game, args)
        finally:
            self._remove_plugin_json_arg(staged_path)
        if result["returncode"] != 0:
            raise WorkerError("plugin_error", str(result.get("data", {}).get("error") or result))
        return result["data"]

    def _plugin_diff(self, params: dict[str, Any]) -> dict[str, Any]:
        game = str(params.get("game") or (self.service.active.game if self.service.active else "")).strip()
        baseline = str(params.get("baseline_path") or "").strip()
        output = str(params.get("output_path") or "").strip()
        package = str(params.get("package_path") or "").strip()
        if not game or not baseline or not output or not package:
            raise WorkerError("bad_request", "game, baseline_path, output_path, and package_path are required")
        args = ["plugin-diff", game, "--baseline", baseline, "--output", output, "--package", package]
        staged_path: Path | None = None
        tables_arg, staged_path = self._plugin_json_arg(params.get("localized_tables"), "localized-diff")
        if tables_arg:
            args.extend(["--localized-tables-json", tables_arg])
        try:
            with self._plugin_core_context():
                result = self._invoke_cli_for_game(game, args)
        finally:
            self._remove_plugin_json_arg(staged_path)
        if result["returncode"] != 0:
            raise WorkerError("plugin_error", str(result.get("data", {}).get("error") or result))
        return result["data"]

    def _plugin_update_preview(self, params: dict[str, Any]) -> dict[str, Any]:
        work_dir = str(params.get("work_dir") or "").strip()
        plugin_path = str(params.get("plugin_path") or "").strip()
        if not work_dir or not plugin_path:
            raise WorkerError("bad_request", "work_dir and plugin_path are required")
        args = ["plugin-update-preview", "--work", work_dir, "--plugin-path", plugin_path]
        staged_path: Path | None = None
        tables_arg, staged_path = self._plugin_json_arg(params.get("localized_tables"), "localized-preview")
        if tables_arg:
            args.extend(["--localized-tables-json", tables_arg])
        try:
            with self._plugin_core_context(Path(work_dir)):
                result = self._invoke_cli(args)
        finally:
            self._remove_plugin_json_arg(staged_path)
        if result["returncode"] != 0:
            raise WorkerError("plugin_error", str(result.get("data", {}).get("error") or result))
        return result["data"]

    def _plugin_update_apply(self, params: dict[str, Any]) -> dict[str, Any]:
        work_dir = str(params.get("work_dir") or "").strip()
        plugin_path = str(params.get("plugin_path") or "").strip()
        new_work_dir = str(params.get("new_work_dir") or "").strip()
        if not work_dir or not plugin_path:
            raise WorkerError("bad_request", "work_dir and plugin_path are required")
        args = ["plugin-update", "--work", work_dir, "--plugin-path", plugin_path]
        if new_work_dir:
            args.extend(["--new-work", new_work_dir])
        staged_path: Path | None = None
        tables_arg, staged_path = self._plugin_json_arg(params.get("localized_tables"), "localized-update")
        if tables_arg:
            args.extend(["--localized-tables-json", tables_arg])
        try:
            with self._plugin_core_context(Path(work_dir)):
                result = self._invoke_cli(args)
        finally:
            self._remove_plugin_json_arg(staged_path)
        if result["returncode"] != 0:
            raise WorkerError("plugin_error", str(result.get("data", {}).get("error") or result))
        return result["data"]

    def _plugin_core_context(self, work_dir: Path | None = None):
        from contextlib import contextmanager
        from translator.plugin_project import CoreWorkerClient, _read_plugin_meta, resolve_core_binary, use_core_worker

        explicit = None
        if work_dir is not None:
            metadata = _read_plugin_meta(work_dir)
            if metadata:
                explicit = metadata.get("core_binary_path")
        binary = resolve_core_binary(explicit)
        if (
            self._plugin_core_client is None
            or self._plugin_core_client.binary != binary
            or self._plugin_core_client.broken
            or self._plugin_core_client.process.poll() is not None
        ):
            self._close_plugin_core()
            self._plugin_core_client = CoreWorkerClient(binary)

        @contextmanager
        def bind():
            with use_core_worker(self._plugin_core_client):
                yield

        return bind()

    def _close_plugin_core(self) -> None:
        client = self._plugin_core_client
        self._plugin_core_client = None
        if client is not None:
            try:
                client.close()
            except Exception as exc:  # noqa: BLE001
                self.stderr.write(f"[bmt-worker] cannot close plugin core worker: {type(exc).__name__}: {exc}\n")
                self.stderr.flush()

    def _estimate(self, params: dict[str, Any]) -> dict[str, Any]:
        raw_game = str(params.get("game") or (self.service.active.game if self.service.active else "")).strip()
        xml_path = str(params.get("xml_path") or "").strip()
        if not raw_game or not xml_path:
            raise WorkerError("bad_request", "game and xml_path are required")
        return self._invoke_cli_for_game(raw_game, ["estimate", xml_path])

    def _update_preview(self, params: dict[str, Any]) -> dict[str, Any]:
        raw_game = str(params.get("game") or (self.service.active.game if self.service.active else "")).strip()
        xml_path = str(params.get("xml_path") or "").strip()
        prev_work = str(params.get("previous_work") or "").strip()
        if not raw_game or not xml_path or not prev_work:
            raise WorkerError("bad_request", "game, xml_path, and previous_work are required")
        result = self._invoke_cli_for_game(raw_game, ["update-preview", xml_path, "--previous-work", prev_work])
        if result["returncode"] != 0:
            raise WorkerError("project_error", str(result.get("data", {}).get("error") or result.get("data") or result))
        return result["data"]

    def _update_apply(self, params: dict[str, Any]) -> dict[str, Any]:
        raw_game = str(params.get("game") or (self.service.active.game if self.service.active else "")).strip()
        xml_path = str(params.get("xml_path") or "").strip()
        prev_work = str(params.get("previous_work") or "").strip()
        if not raw_game or not xml_path or not prev_work:
            raise WorkerError("bad_request", "game, xml_path, and previous_work are required")
        args = ["update", xml_path, "--previous-work", prev_work]
        new_work = str(params.get("new_work_dir") or "").strip()
        if new_work:
            args.extend(["--work", new_work])
        only = params.get("only")
        if only is not None:
            if not isinstance(only, list) or any(not isinstance(value, str) for value in only):
                raise WorkerError("bad_request", "only must be an array of category names")
            if only:
                args.extend(["--only", ",".join(only)])
        result = self._invoke_cli_for_game(raw_game, args)
        if result["returncode"] != 0:
            raise WorkerError("project_error", str(result.get("data", {}).get("error") or result.get("data") or result))
        return result["data"]

    def _verify_output(self, params: dict[str, Any]) -> dict[str, Any]:
        sess = self._require_project()
        xml_path = str(params.get("xml_path") or "").strip()
        if not xml_path:
            mf = sess.work_dir / "manifest.json"
            if mf.is_file():
                try:
                    xml_path = str(json.loads(mf.read_text(encoding="utf-8")).get("mod_xml") or "").strip()
                except (OSError, ValueError):
                    xml_path = ""
        if not xml_path:
            raise WorkerError("bad_request", "xml_path is required (not found in manifest.json)")
        args = ["verify-output", xml_path, "--work", str(sess.work_dir)]
        if params.get("output_path"):
            args.extend(["--output", str(params["output_path"])])
        return self._invoke_cli(args)

    def _review_items(self, params: dict[str, Any]) -> dict[str, Any]:
        sess = self._require_project()
        action = str(params.get("action") or "export").strip().lower()
        if action == "export":
            out_file = str(params.get("file_path") or "").strip()
            target = Path(out_file) if out_file else (sess.work_dir / "reports" / "review_export.jsonl")
            if target.resolve() == (sess.work_dir / "reports" / "review.jsonl").resolve():
                raise WorkerError("bad_request", "file_path cannot overwrite source reports/review.jsonl")
            target.parent.mkdir(parents=True, exist_ok=True)
            args = ["export-review", "--work", str(sess.work_dir), "--output", str(target)]
            res = self._invoke_cli(args)
            raw_limit = params.get("limit")
            try:
                limit = max(1, min(200, int(50 if raw_limit is None else raw_limit)))
            except (TypeError, ValueError):
                limit = 50
            items: list[dict[str, Any]] = []
            total = 0
            if target.is_file():
                try:
                    for line in target.read_text(encoding="utf-8").splitlines():
                        line = line.strip()
                        if not line:
                            continue
                        total += 1
                        if len(items) < limit:
                            try:
                                obj = json.loads(line)
                                items.append(obj if isinstance(obj, dict) else {"raw": obj})
                            except ValueError:
                                items.append({"raw": line})
                except OSError:
                    pass
            return {
                **res,
                "file_path": str(target),
                "items": items,
                "total": total,
                "truncated": total > len(items),
            }
        if action == "import":
            if sess.read_only:
                raise WorkerError("conflict", "project is opened read_only")
            fp = str(params.get("file_path") or "").strip()
            items = params.get("items")
            if not fp and isinstance(items, list) and items:
                rev_dir = sess.work_dir / "state" / "reviews"
                rev_dir.mkdir(parents=True, exist_ok=True)
                tag = hashlib.sha256(json.dumps(items, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:12]
                tmp_jsonl = rev_dir / f"_inline_review_{tag}.jsonl"
                tmp_jsonl.write_text("\n".join(json.dumps(it, ensure_ascii=False) for it in items) + "\n", encoding="utf-8")
                fp = str(tmp_jsonl)
            if not fp:
                raise WorkerError("bad_request", "file_path or items list is required for action='import'")
            return self._invoke_cli(["import-review", "--work", str(sess.work_dir), "--input", fp])
        raise WorkerError("bad_request", f"invalid action '{action}'; expected export or import")

    def _glossary_review(self, params: dict[str, Any]) -> dict[str, Any]:
        sess = self._require_project()
        is_component = str(params.get("kind") or "term").strip().lower() == "component"
        cmd = "glossary-component-review" if is_component else "glossary-review"
        args = [cmd, "--work", str(sess.work_dir)]
        action = str(params.get("action") or "").strip()
        if action:
            if sess.read_only:
                raise WorkerError("conflict", "project is opened read_only")
            if is_component and params.get("component_id"):
                args.extend(["--component-id", str(params["component_id"])])
            elif not is_component and params.get("issue_id"):
                args.extend(["--issue-id", str(params["issue_id"])])
            args.extend(["--action", action])
            if params.get("translation"):
                args.extend(["--translation", str(params["translation"])])
            if params.get("author"):
                args.extend(["--author", str(params["author"])])
            if params.get("reason"):
                args.extend(["--reason", str(params["reason"])])
            forms = params.get("forms")
            if is_component and isinstance(forms, list) and forms:
                args.extend(["--forms", *[str(f) for f in forms]])
        return self._invoke_cli(args)

    def _attach_inline_task_payload(self, res: dict[str, Any]) -> dict[str, Any]:
        """Attach task_payload from task_file (<= 512 KB) when CLI did not inline it."""
        data = res.get("data")
        if isinstance(data, dict):
            candidates = [data]
            nxt = data.get("next_task")
            if isinstance(nxt, dict):
                candidates.append(nxt)
            for slot in candidates:
                # Only skip when explicitly excluded for exceeding the MCP transport limit (TOK-06);
                # never starve MCP agents due to the CLI's smaller 8 KB stdout default!
                if slot.get("inline_reason") == "over_mcp_limit":
                    continue
                if not slot.get("task_payload") and slot.get("task_file"):
                    tf = Path(str(slot["task_file"]))
                    if tf.is_file() and tf.stat().st_size <= 512 * 1024:
                        try:
                            slot["task_payload"] = json.loads(tf.read_text(encoding="utf-8"))
                            slot.pop("inline_omitted", None)
                        except (OSError, ValueError):
                            pass
                # Attach deterministic ruleset_id when task_payload carries rules (TOK-07).
                tp = slot.get("task_payload")
                if isinstance(tp, dict) and tp.get("rules") and not tp.get("ruleset_id"):
                    game_id = getattr(getattr(self.service, "active", None), "game", "") or ""
                    tp["ruleset_id"] = compute_ruleset_id(game_id, str(tp.get("kind") or ""), str(tp.get("rules") or ""))
        return res

    def _task_next(self, params: dict[str, Any]) -> dict[str, Any]:
        sess = self._require_project()
        self._check_generation(params, sess)
        if sess.read_only:
            raise WorkerError("conflict", "project is opened read_only; reopen with read_only=false to issue tasks")
        if self.cancel_event.is_set():
            raise WorkerError("conflict", "session is cancelled")
        try:
            call_scope = normalize_only_scope(params.get("only"), present="only" in params) if "only" in params else None
            eff_scope = narrow_scope(sess.only_scope, call_scope)
            if eff_scope is not None:
                manifest, _ = _read_manifest_ro(sess.work_dir)
                validate_scope_prepared(manifest, eff_scope)
        except ScopeError as exc:
            raise WorkerError(exc.code, exc.message) from exc
        args = ["next-task", "--work", str(sess.work_dir)]
        if params.get("pack_scenes", True):
            args.append("--pack-scenes")
        if params.get("inline", True):
            args.extend(["--inline", "auto", "--inline-max-bytes", "524288"])
        if params.get("worker"):
            args.extend(["--worker", str(params["worker"])])
        if eff_scope is not None:
            args.extend(["--only", ",".join(eff_scope)])
        res = self._invoke_cli(args)
        if eff_scope is not None and isinstance(res.get("data"), dict):
            res["data"].setdefault("effective_only", list(eff_scope))
        return self._attach_inline_task_payload(res) if params.get("inline", True) else res

    def _ops_ledger_path(self, work_dir: Path) -> Path:
        return work_dir / "state" / "worker_ops.json"

    def _load_ops_ledger(self, work_dir: Path) -> dict[str, Any]:
        """Read legacy worker_ops.json strictly; never treat corrupt JSON as empty (BMT-09)."""
        p = self._ops_ledger_path(work_dir)
        if not p.is_file():
            return {}
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise WorkerError("internal_error", f"corrupt worker_ops.json: {exc}") from exc
        if not isinstance(data, dict):
            raise WorkerError("internal_error", "corrupt worker_ops.json: expected JSON object")
        return data

    def _save_ops_ledger(self, work_dir: Path, ledger: dict[str, Any]) -> None:
        p = self._ops_ledger_path(work_dir)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)

    def _lookup_worker_op(self, sess: Any, op_id: str) -> dict[str, Any] | None:
        """Check SQLite worker_ops first, migrating legacy worker_ops.json entry if present."""
        st = ProjectState(sess.work_dir)
        entry = st.get_worker_op(op_id)
        if entry is not None:
            return entry
        legacy = self._load_ops_ledger(sess.work_dir)
        leg_entry = legacy.get(op_id)
        if isinstance(leg_entry, dict):
            if st.db_path.is_file():
                st.record_worker_op(
                    op_id=op_id,
                    project_id=sess.project_id,
                    task_id=str(leg_entry.get("task_id") or ""),
                    worker_id=str(leg_entry.get("worker") or ""),
                    fingerprint=str(leg_entry.get("fingerprint") or ""),
                    want_next=bool(leg_entry.get("want_next", False)),
                    status="accepted",
                    outcome=leg_entry.get("outcome") if isinstance(leg_entry.get("outcome"), dict) else None,
                    recorded_at=float(leg_entry.get("recorded_at") or time.time()),
                )
            return {
                "op_id": op_id,
                "project_id": sess.project_id,
                "task_id": leg_entry.get("task_id"),
                "worker_id": leg_entry.get("worker"),
                "fingerprint": leg_entry.get("fingerprint"),
                "status": "accepted",
                "recorded_at": leg_entry.get("recorded_at"),
                "outcome": leg_entry.get("outcome"),
            }
        return None

    def _lookup_one(
        self,
        sess: Any,
        query: str,
        source: str,
        limit: int,
        *,
        grup: str = "",
        champ: str = "",
        mode: str = "full",
    ) -> dict[str, Any]:
        query_l = query.strip().lower()
        if not query_l:
            raise WorkerError("bad_request", "query is required")

        matches: list[dict[str, Any]] = []
        if source in ("glossary", "all"):
            dec_path = sess.work_dir / "state" / "glossary_decisions.json"
            if dec_path.is_file():
                ck = CacheKey(
                    game=sess.game,
                    project_id=sess.project_id,
                    xml_sha256=sess.source_xml_sha256,
                    kind="glossary_decisions_index",
                    subkey="v1",
                    glossary_sig=file_stat_sig(dec_path),
                    sqlite_sig=(0, 0),
                    bdd_sig=(0, 0),
                )
                indexed = self.cache.get(ck)
                if indexed is None:
                    try:
                        raw = json.loads(dec_path.read_text(encoding="utf-8"))
                    except (OSError, ValueError) as exc:
                        raise WorkerError("internal_error", f"cannot read glossary_decisions.json: {exc}") from exc
                    entries = raw if isinstance(raw, list) else (list(raw.values()) if isinstance(raw, dict) else [])
                    indexed = [(json.dumps(item, ensure_ascii=False).lower(), item) for item in entries]
                    self.cache.set(ck, indexed)
                for blob, item in indexed:
                    if query_l in blob:
                        matches.append(item)
                        if len(matches) >= limit:
                            break

        bdd_matches: list[dict[str, Any]] = []
        bdd_info: dict[str, Any] | None = None
        if source in ("bdd", "all") and sess.profile is not None and sess.profile.bdd_path:
            from translator.bdd_store import search_bdd_rows

            bdd_sig = file_stat_sig(Path(sess.profile.bdd_path))
            neg_game_key = f"{sess.game}:{bdd_sig[0]}:{bdd_sig[1]}:{grup.upper()}:{champ.upper()}"
            if self.neg_bdd_cache.has_confirmed_miss(neg_game_key, "bdd", mode, query):
                bdd_info = {
                    "status": "ready",
                    "mode": mode,
                    "query": query_l,
                    "matches": [],
                    "total": 0,
                    "candidate_total": 0,
                    "truncated": False,
                    "scan_capped": False,
                    "cached_miss": True,
                    "limit": limit,
                    "tiers": {"context_exact": 0, "exact": 0, "normalized": 0, "phrase": 0, "substring": 0},
                    "context": {"grup": grup.upper(), "champ": champ.upper()} if (grup or champ) else None,
                }
            else:
                bdd_info = search_bdd_rows(
                    sess.profile.bdd_path,
                    query,
                    limit=limit,
                    grup=grup,
                    champ=champ,
                    mode=mode,
                )
                if bdd_info.get("status") == "error":
                    raise WorkerError("bdd_read_error", str(bdd_info.get("error") or "cannot query bdd.sqlite"))
                self.neg_bdd_cache.record(neg_game_key, "bdd", mode, query, bdd_info)
            bdd_matches = list(bdd_info.get("matches") or [])

        bdd_status = bdd_info.get("status") if bdd_info is not None else "unavailable"
        bdd_meta = None
        if bdd_info is not None:
            bdd_meta = {
                "status": bdd_info.get("status"),
                "tiers": bdd_info.get("tiers"),
                "candidate_total": bdd_info.get("candidate_total"),
                "truncated": bdd_info.get("truncated"),
                "context": bdd_info.get("context"),
            }

        if source == "bdd":
            return {
                "query": query_l,
                "source": source,
                "matches": bdd_matches,
                "total": len(bdd_matches),
                "truncated": bool(bdd_info and bdd_info.get("truncated")),
                "bdd_status": bdd_status,
                "bdd": bdd_meta,
            }
        if source == "all":
            return {
                "query": query_l,
                "source": source,
                "matches": matches,
                "total": len(matches),
                "bdd_matches": bdd_matches,
                "bdd_total": len(bdd_matches),
                "bdd_status": bdd_status,
                "bdd": bdd_meta,
                "truncated": len(matches) >= limit or bool(bdd_info and bdd_info.get("truncated")),
            }
        return {"query": query_l, "matches": matches, "total": len(matches), "truncated": len(matches) >= limit}

    def _glossary_lookup(self, params: dict[str, Any]) -> dict[str, Any]:
        """Pointwise or batched read-only glossary and/or BDD lookup without spawning CLI (WM-08.04)."""
        sess = self._require_project()
        raw_limit = params.get("limit")
        try:
            limit = max(1, min(50, int(10 if raw_limit is None else raw_limit)))
        except (TypeError, ValueError) as exc:
            raise WorkerError("bad_request", f"invalid limit: {raw_limit}") from exc
        source = str(params.get("source") or "glossary").strip().lower()
        if source not in ("glossary", "bdd", "all"):
            raise WorkerError("bad_request", f"invalid source '{source}'; expected glossary, bdd, or all")

        grup = str(params.get("grup") or params.get("context_grup") or "").strip()
        champ = str(params.get("champ") or params.get("context_champ") or "").strip()
        mode = str(params.get("mode") or "full").strip().lower()
        if mode not in ("auto", "exact", "examples", "full"):
            raise WorkerError("bad_request", f"invalid mode '{mode}'; expected auto, exact, examples, or full")

        queries = params.get("queries")
        if isinstance(queries, list):
            cleaned = [str(q).strip() for q in queries if str(q).strip()]
            if not cleaned:
                raise WorkerError("bad_request", "queries list is empty")
            if len(cleaned) > 20:
                raise WorkerError("bad_request", "at most 20 queries per batch")
            results = [
                self._lookup_one(sess, q, source, limit, grup=grup, champ=champ, mode=mode)
                for q in cleaned
            ]
            return {"source": source, "mode": mode, "count": len(results), "results": results}

        query = str(params.get("query") or "")
        return self._lookup_one(sess, query, source, limit, grup=grup, champ=champ, mode=mode)

    def _task_submit(self, params: dict[str, Any]) -> dict[str, Any]:
        sess = self._require_project()
        self._check_generation(params, sess)
        if sess.read_only:
            raise WorkerError("conflict", "project is opened read_only")
        task_id = str(params.get("task_id") or "").strip()
        resp_path = str(params.get("response_path") or "").strip()
        inline_resp = params.get("response")
        temp_file: Path | None = None
        if not task_id:
            raise WorkerError("bad_request", "task_id is required")
        if "/" in task_id or "\\" in task_id or ".." in task_id or "\x00" in task_id:
            raise WorkerError("bad_request", f"invalid task_id: {task_id}")
        if not resp_path and isinstance(inline_resp, dict):
            ans_dir = sess.work_dir / "state" / "answers"
            ans_dir.mkdir(parents=True, exist_ok=True)
            tag = hashlib.sha256(json.dumps(inline_resp, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:12]
            temp_file = ans_dir / f"_inline_{task_id}_{tag}.json"
            temp_file.write_text(json.dumps(inline_resp, ensure_ascii=False), encoding="utf-8")
            resp_path = str(temp_file)
        if not resp_path:
            raise WorkerError("bad_request", "response_path or response object is required")
        worker_id = str(params.get("worker") or "").strip()
        op_id = str(params.get("op_id") or "").strip()
        want_next = bool(params.get("next"))
        try:
            call_scope = normalize_only_scope(params.get("only"), present="only" in params) if "only" in params else None
            eff_scope = narrow_scope(sess.only_scope, call_scope)
        except ScopeError as exc:
            raise WorkerError(exc.code, exc.message) from exc

        # Canonical content fingerprint independent of temp file path (BMT-09, BMT-13 includes scope).
        content_sha = ""
        rp = Path(resp_path)
        if rp.is_file():
            raw_bytes = rp.read_bytes()
            try:
                parsed = json.loads(raw_bytes.decode("utf-8"))
                content_sha = hashlib.sha256(
                    json.dumps(parsed, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                ).hexdigest()
            except ValueError:
                content_sha = hashlib.sha256(raw_bytes).hexdigest()
        scope_tag = ",".join(eff_scope) if eff_scope is not None else ""
        fp_src = f"{task_id}|{worker_id}|{want_next}|{scope_tag}|{content_sha}"
        fingerprint = hashlib.sha256(fp_src.encode("utf-8")).hexdigest()

        st = ProjectState(sess.work_dir)
        if op_id:
            # First check legacy worker_ops.json (raises explicit error if corrupt) and migrate into SQLite.
            existing = self._lookup_worker_op(sess, op_id)
            if existing is not None:
                if existing.get("fingerprint") != fingerprint:
                    raise WorkerError("conflict", f"op_id '{op_id}' already used with a different payload")
                if existing.get("status") == "accepted" and isinstance(existing.get("outcome"), dict):
                    return {**existing["outcome"], "op_id": op_id, "replayed": True, "status": "accepted"}
                if existing.get("status") == "pending":
                    raise WorkerError("conflict", f"op_id '{op_id}' is still pending; inspect operation.status before retrying")

            if st.db_path.is_file():
                res = st.begin_worker_op(
                    op_id=op_id,
                    project_id=sess.project_id,
                    task_id=task_id,
                    worker_id=worker_id,
                    fingerprint=fingerprint,
                    want_next=want_next,
                )
                if not res["inserted"]:
                    entry = res["entry"]
                    if entry.get("fingerprint") != fingerprint:
                        raise WorkerError("conflict", f"op_id '{op_id}' already used with a different payload")
                    if entry.get("status") == "accepted" and isinstance(entry.get("outcome"), dict):
                        return {**entry["outcome"], "op_id": op_id, "replayed": True, "status": "accepted"}
                    raise WorkerError("conflict", f"op_id '{op_id}' is still {entry.get('status')}; inspect operation.status")

        if self._fault_hook is not None:
            self._fault_hook("before_commit")

        args = ["submit-task", "--work", str(sess.work_dir), "--task-id", task_id, "--response", resp_path]
        if worker_id:
            args.extend(["--worker", worker_id])
        if want_next:
            args.extend(["--next", "--inline", "auto", "--inline-max-bytes", "524288"])
        if eff_scope is not None:
            args.extend(["--only", ",".join(eff_scope)])
        try:
            outcome = self._invoke_cli(args)
            if want_next:
                outcome = self._attach_inline_task_payload(outcome)
        except Exception as exc:
            if op_id and st.db_path.is_file():
                st.fail_worker_op(op_id=op_id, error_text=f"{type(exc).__name__}: {exc}")
            raise

        if self._fault_hook is not None:
            self._fault_hook("after_translation_commit")

        if op_id:
            dispatch_id = ""
            if isinstance(outcome.get("data"), dict):
                dispatch_id = str(outcome["data"].get("dispatch_id") or "")
            if st.db_path.is_file():
                st.complete_worker_op(op_id=op_id, outcome=outcome, dispatch_id=dispatch_id)
            else:
                ledger = self._load_ops_ledger(sess.work_dir)
                ledger[op_id] = {
                    "op_id": op_id,
                    "task_id": task_id,
                    "worker": worker_id,
                    "fingerprint": fingerprint,
                    "want_next": want_next,
                    "recorded_at": time.time(),
                    "outcome": outcome,
                }
                self._save_ops_ledger(sess.work_dir, ledger)
            if self._fault_hook is not None:
                self._fault_hook("before_response")
            final_outcome = {**outcome, "op_id": op_id, "replayed": False, "status": "accepted"}
            if params.get("compact_ack") and isinstance(final_outcome.get("data"), dict):
                final_outcome["data"] = compact_submit_ack(final_outcome["data"])
            return final_outcome
        if params.get("compact_ack") and isinstance(outcome.get("data"), dict):
            outcome = {**outcome, "data": compact_submit_ack(outcome["data"])}
        return outcome

    def _operation_status(self, params: dict[str, Any]) -> dict[str, Any]:
        sess = self._require_project()
        op_id = str(params.get("op_id") or "").strip()
        if not op_id:
            raise WorkerError("bad_request", "op_id is required")
        entry = self._lookup_worker_op(sess, op_id)
        if entry is None:
            raise WorkerError("not_found", f"operation not found: {op_id}")
        return {
            "op_id": op_id,
            "project_id": entry.get("project_id", sess.project_id),
            "task_id": entry.get("task_id"),
            "dispatch_id": entry.get("dispatch_id", ""),
            "worker": entry.get("worker_id") or entry.get("worker"),
            "status": entry.get("status", "accepted"),
            "recorded_at": entry.get("recorded_at"),
            "outcome": entry.get("outcome"),
            "error_text": entry.get("error_text"),
        }

    def _finalize(self, params: dict[str, Any]) -> dict[str, Any]:
        sess = self._require_project()
        xml_path = str(params.get("xml_path") or "").strip()
        out_path = str(params.get("output_path") or "").strip()
        dry_run = bool(params.get("dry_run"))
        allow_partial = bool(params.get("allow_partial"))
        if not xml_path or not out_path:
            raise WorkerError("bad_request", "xml_path and output_path are required")
        info = inspect_project(sess.work_dir, game=sess.game)
        incomplete = {
            k: v for k, v in (info.get("categories") or {}).items()
            if v.get("status") != "complete"
        }
        would_block = info.get("stage") != "ready_to_finalize"
        if not dry_run and not allow_partial and would_block:
            summary = ", ".join(
                f"{k}={v['status']}(rem={v['remaining']},rev={v['review']})"
                for k, v in sorted(incomplete.items())
            )
            raise WorkerError(
                "conflict",
                f"cannot finalize incomplete project (stage={info.get('stage')}, "
                f"remaining={info.get('remaining_records')}, open={info.get('open_tasks')}, "
                f"partial={info.get('partial_tasks')}, review={info.get('review_records')}, "
                f"categories=[{summary}]). Finish remaining tasks or pass allow_partial=true.",
            )
        args = ["finalize", xml_path, "--work", str(sess.work_dir), "--output", out_path]
        if dry_run:
            args.append("--dry-run")
        res = self._invoke_cli(args)
        return {
            **res,
            "stage": info.get("stage"),
            "categories": info.get("categories") or {},
            "would_block": would_block,
            "allow_partial": allow_partial,
        }

    def _session_pause(self, _params: dict[str, Any]) -> dict[str, Any]:
        self.pause_event.set()
        return {"paused": True}

    def _session_resume(self, _params: dict[str, Any]) -> dict[str, Any]:
        self.pause_event.clear()
        return {"paused": False}

    def _session_cancel(self, _params: dict[str, Any]) -> dict[str, Any]:
        self.cancel_event.set()
        return {"cancelled": True}

    def handle_line(self, line: str) -> None:
        raw = line.strip()
        if not raw:
            return
        if len(raw.encode("utf-8", errors="replace")) > MAX_LINE_BYTES:
            self._emit({"request_id": None, "ok": False, "error": {"code": "bad_request", "message": "message exceeds MAX_LINE_BYTES"}})
            return
        try:
            msg = json.loads(raw)
        except ValueError as exc:
            self._emit({"request_id": None, "ok": False, "error": {"code": "bad_request", "message": f"invalid JSON: {exc}"}})
            return
        if not isinstance(msg, dict):
            self._emit({"request_id": None, "ok": False, "error": {"code": "bad_request", "message": "request must be a JSON object"}})
            return

        req_id = msg.get("request_id")
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        handler = self._handlers.get(method)
        if handler is None:
            self._emit({"request_id": req_id, "ok": False, "error": {"code": "bad_request", "message": f"unknown method: {method}"}})
            return

        try:
            res = handler(params)
            active = self.service.active
            self._emit({
                "request_id": req_id,
                "ok": True,
                "session_id": self.service.session_id,
                "generation": active.generation if active is not None else 0,
                "result": res,
            })
        except WorkerError as exc:
            self._emit({"request_id": req_id, "ok": False, "error": {"code": exc.code, "message": exc.message}})
        except Exception as exc:  # noqa: BLE001
            self.stderr.write(f"[bmt-worker] error in {method}: {type(exc).__name__}: {exc}\n")
            self.stderr.flush()
            self._emit({"request_id": req_id, "ok": False, "error": {"code": "internal_error", "message": f"{type(exc).__name__}: {exc}"}})

    def run(self) -> int:
        try:
            for line in self.stdin:
                self.handle_line(line)
        finally:
            self.service.close_project()
            self._close_plugin_core()
        return 0
