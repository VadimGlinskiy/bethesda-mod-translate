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
from translator.game_profiles import apply_game_profile, canonicalize_game_id
from translator.service import ProjectService, inspect_project

PROTOCOL_VERSION = "1.0"
MAX_LINE_BYTES = 8 * 1024 * 1024
CAPABILITIES = (
    "engine.info",
    "health",
    "project.inspect",
    "project.open",
    "project.close",
    "progress",
    "doctor",
    "glossary.lookup",
    "repair.stale_temp",
    "task.next",
    "task.submit",
    "operation.status",
    "finalize",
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
        self.pause_event = threading.Event()
        self.cancel_event = threading.Event()
        self.started_at = time.time()
        self._out_lock = threading.Lock()
        self._handlers = {
            "engine.info": self._engine_info,
            "health": self._health,
            "project.inspect": self._project_inspect,
            "project.open": self._project_open,
            "project.close": self._project_close,
            "progress": self._progress,
            "doctor": self._doctor,
            "glossary.lookup": self._glossary_lookup,
            "repair.stale_temp": self._repair_stale_temp,
            "task.next": self._task_next,
            "task.submit": self._task_submit,
            "operation.status": self._operation_status,
            "finalize": self._finalize,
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
        return {
            "protocol_version": PROTOCOL_VERSION,
            "engine": "bethesda-mod-translate",
            "mode": "unified-in-process",
            "pid": os.getpid(),
            "games": sorted((self.profiles.get("games") or {}).keys()),
            "capabilities": list(CAPABILITIES),
        }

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
            )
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

    def _progress(self, _params: dict[str, Any]) -> dict[str, Any]:
        sess = self._require_project()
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
        return {"session": sess.to_dict(), "progress": info}

    def _doctor(self, params: dict[str, Any]) -> dict[str, Any]:
        game = str(params.get("game") or "")
        games_cfg = self.profiles.get("games") or {}
        checks: dict[str, Any] = {
            "pid": os.getpid(),
            "protocol_version": PROTOCOL_VERSION,
            "source_of_truth": {
                "translations_and_queue": "state/project.sqlite",
                "output_chunks": "out/*.json",
                "glossary_decisions": "state/glossary_decisions.json",
                "worker_operations": "state/worker_ops.json",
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

    def _invoke_cli(self, sub_args: list[str]) -> dict[str, Any]:
        sess = self._require_project()
        if not sess.game:
            raise WorkerError("bad_request", "GAME_PROFILE_MISSING: active session has no resolved game profile")
        import io
        from contextlib import redirect_stdout
        prof = apply_game_profile(sess.game, profiles=self.profiles or None)
        from translator import eet_tool_impl

        buf = io.StringIO()
        old_argv = sys.argv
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

    def _task_next(self, params: dict[str, Any]) -> dict[str, Any]:
        sess = self._require_project()
        if sess.read_only:
            raise WorkerError("conflict", "project is opened read_only; reopen with read_only=false to issue tasks")
        if self.cancel_event.is_set():
            raise WorkerError("conflict", "session is cancelled")
        args = ["next-task", "--work", str(sess.work_dir)]
        if params.get("pack_scenes", True):
            args.append("--pack-scenes")
        if params.get("inline", True):
            args.append("--inline")
        if params.get("worker"):
            args.extend(["--worker", str(params["worker"])])
        return self._invoke_cli(args)

    def _ops_ledger_path(self, work_dir: Path) -> Path:
        return work_dir / "state" / "worker_ops.json"

    def _load_ops_ledger(self, work_dir: Path) -> dict[str, Any]:
        p = self._ops_ledger_path(work_dir)
        if not p.is_file():
            return {}
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_ops_ledger(self, work_dir: Path, ledger: dict[str, Any]) -> None:
        p = self._ops_ledger_path(work_dir)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)

    def _glossary_lookup(self, params: dict[str, Any]) -> dict[str, Any]:
        """Pointwise read-only glossary lookup without loading full GLOSSARY.md (WM-08.04)."""
        sess = self._require_project()
        query = str(params.get("query") or "").strip().lower()
        limit = max(1, min(50, int(params.get("limit") or 10)))
        if not query:
            raise WorkerError("bad_request", "query is required")
        dec_path = sess.work_dir / "state" / "glossary_decisions.json"
        if not dec_path.is_file():
            return {"query": query, "matches": [], "total": 0}
        try:
            raw = json.loads(dec_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise WorkerError("internal_error", f"cannot read glossary_decisions.json: {exc}") from exc
        entries = raw if isinstance(raw, list) else (list(raw.values()) if isinstance(raw, dict) else [])
        matches = []
        for item in entries:
            blob = json.dumps(item, ensure_ascii=False).lower()
            if query in blob:
                matches.append(item)
                if len(matches) >= limit:
                    break
        return {"query": query, "matches": matches, "total": len(matches), "truncated": len(matches) >= limit}

    def _task_submit(self, params: dict[str, Any]) -> dict[str, Any]:
        sess = self._require_project()
        if sess.read_only:
            raise WorkerError("conflict", "project is opened read_only")
        task_id = str(params.get("task_id") or "").strip()
        resp_path = str(params.get("response_path") or "").strip()
        inline_resp = params.get("response")
        temp_file: Path | None = None
        if not task_id:
            raise WorkerError("bad_request", "task_id is required")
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

        fp_src = f"{task_id}|{worker_id}|{resp_path}|{bool(params.get('next'))}"
        rp = Path(resp_path)
        if rp.is_file():
            fp_src += "|" + hashlib.sha256(rp.read_bytes()).hexdigest()
        fingerprint = hashlib.sha256(fp_src.encode("utf-8")).hexdigest()

        if op_id:
            ledger = self._load_ops_ledger(sess.work_dir)
            existing = ledger.get(op_id)
            if isinstance(existing, dict):
                if existing.get("fingerprint") != fingerprint:
                    raise WorkerError("conflict", f"op_id '{op_id}' already used with a different payload")
                return {**existing["outcome"], "op_id": op_id, "replayed": True}

        args = ["submit-task", "--work", str(sess.work_dir), "--task-id", task_id, "--response", resp_path]
        if worker_id:
            args.extend(["--worker", worker_id])
        if params.get("next"):
            args.append("--next")
        outcome = self._invoke_cli(args)

        if op_id:
            ledger = self._load_ops_ledger(sess.work_dir)
            ledger[op_id] = {
                "op_id": op_id,
                "task_id": task_id,
                "worker": worker_id,
                "fingerprint": fingerprint,
                "recorded_at": time.time(),
                "outcome": outcome,
            }
            self._save_ops_ledger(sess.work_dir, ledger)
            return {**outcome, "op_id": op_id, "replayed": False}
        return outcome

    def _operation_status(self, params: dict[str, Any]) -> dict[str, Any]:
        sess = self._require_project()
        op_id = str(params.get("op_id") or "").strip()
        if not op_id:
            raise WorkerError("bad_request", "op_id is required")
        ledger = self._load_ops_ledger(sess.work_dir)
        entry = ledger.get(op_id)
        if not isinstance(entry, dict):
            raise WorkerError("not_found", f"operation not found: {op_id}")
        return {
            "op_id": op_id,
            "task_id": entry.get("task_id"),
            "worker": entry.get("worker"),
            "recorded_at": entry.get("recorded_at"),
            "outcome": entry.get("outcome"),
        }

    def _finalize(self, params: dict[str, Any]) -> dict[str, Any]:
        sess = self._require_project()
        xml_path = str(params.get("xml_path") or "").strip()
        out_path = str(params.get("output_path") or "").strip()
        if not xml_path or not out_path:
            raise WorkerError("bad_request", "xml_path and output_path are required")
        args = ["finalize", xml_path, "--work", str(sess.work_dir), "--output", out_path]
        if params.get("dry_run"):
            args.append("--dry-run")
        return self._invoke_cli(args)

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
        return 0
