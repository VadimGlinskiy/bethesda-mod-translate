"""Zero-dependency local MCP (JSON-RPC 2.0 over stdio) server for bethesda-mod-translate (WM-07).

Run:
    python bethesda_translate.py mcp --stdio
    bethesda-translate.exe mcp --stdio --allowed-root D:\\Mods
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, TextIO

from translator.worker import WorkerServer

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "bethesda-mod-translate", "version": "1.0.3"}

# Minimal, unambiguous toolset shared across all 6 games (game selected explicitly via parameter).
TOOLS: list[dict[str, Any]] = [
    {
        "name": "bmt_engine_info",
        "description": "Return protocol version, supported Bethesda games, and capabilities.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "bmt_project_inspect",
        "description": "Read-only inspection of a mod translation work directory and optional XML.",
        "inputSchema": {
            "type": "object",
            "required": ["work_dir"],
            "properties": {
                "work_dir": {"type": "string"},
                "xml_path": {"type": "string"},
                "game": {"type": "string"},
            },
        },
    },
    {
        "name": "bmt_work_discover",
        "description": "Read-only discovery of the latest matching XML or plugin work revision. Reports ambiguity instead of guessing.",
        "inputSchema": {
            "type": "object",
            "required": ["game", "source_path", "source_kind"],
            "properties": {
                "game": {"type": "string"},
                "source_path": {"type": "string"},
                "source_kind": {"type": "string", "enum": ["xml", "plugin"]},
                "work_root": {"type": "string"},
            },
        },
    },
    {
        "name": "bmt_resume",
        "description": "Discover a source and resume only an exact existing project; return diagnostics and scoped progress without creating or updating work.",
        "inputSchema": {
            "type": "object",
            "required": ["game", "source_path", "source_kind"],
            "properties": {
                "game": {"type": "string"},
                "source_path": {"type": "string"},
                "source_kind": {"type": "string", "enum": ["xml", "plugin"]},
                "work_root": {"type": "string"},
                "only": {"type": "array", "items": {"type": "string"}},
                "read_only": {"type": "boolean"},
            },
        },
    },
    {
        "name": "bmt_project_open",
        "description": "Open one active translation project on this MCP session.",
        "inputSchema": {
            "type": "object",
            "required": ["work_dir"],
            "properties": {
                "work_dir": {"type": "string"},
                "xml_path": {"type": "string"},
                "game": {"type": "string"},
                "read_only": {"type": "boolean"},
                "only": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "name": "bmt_project_close",
        "description": "Close the active project and invalidate its session generation.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "bmt_progress",
        "description": "Read-only status/progress of the active translation project (optional temporary only filter).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "only": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "name": "bmt_doctor",
        "description": "Read-only diagnostics (BDD readiness, source_of_truth map, stale *.tmp files).",
        "inputSchema": {"type": "object", "properties": {"game": {"type": "string"}}},
    },
    {
        "name": "bmt_task_next",
        "description": "Issue the next translation task for the active project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pack_scenes": {"type": "boolean"},
                "inline": {"type": "boolean"},
                "worker": {"type": "string"},
                "only": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "name": "bmt_glossary_lookup",
        "description": "Pointwise or batched read-only lookup in project glossary and/or official game BDD (source: glossary|bdd|all).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "queries": {"type": "array", "items": {"type": "string"}},
                "source": {"type": "string", "enum": ["glossary", "bdd", "all"]},
                "mode": {"type": "string", "enum": ["auto", "exact", "examples", "full"]},
                "limit": {"type": "integer"},
                "grup": {"type": "string", "description": "Optional BDD GRUP context to rank matching rows first (TOK-03)."},
                "champ": {"type": "string", "description": "Optional BDD CHAMP context to rank matching rows first (TOK-03)."},
            },
        },
    },
    {
        "name": "bmt_project_start",
        "description": "Prepare/start a project (supports optional --only filter) and open it for translation.",
        "inputSchema": {
            "type": "object",
            "required": ["game", "work_dir"],
            "properties": {
                "game": {"type": "string"},
                "work_dir": {"type": "string"},
                "xml_path": {"type": "string"},
                "only": {"type": "array", "items": {"type": "string"}},
                "read_only": {"type": "boolean"},
            },
        },
    },
    {
        "name": "bmt_project_extend_scope",
        "description": "Extend the prepared category scope of the active project (backs up and re-buckets existing out/*.json safely).",
        "inputSchema": {
            "type": "object",
            "required": ["only"],
            "properties": {
                "only": {"type": "array", "items": {"type": "string"}},
                "xml_path": {"type": "string"},
            },
        },
    },
    {
        "name": "bmt_estimate",
        "description": "Read-only volume estimate for a mod XML without starting a project.",
        "inputSchema": {
            "type": "object",
            "required": ["game", "xml_path"],
            "properties": {
                "game": {"type": "string"},
                "xml_path": {"type": "string"},
            },
        },
    },
    {
        "name": "bmt_update_preview",
        "description": "Read-only diff preview of a new mod XML against a previous work directory.",
        "inputSchema": {
            "type": "object",
            "required": ["game", "xml_path", "previous_work"],
            "properties": {
                "game": {"type": "string"},
                "xml_path": {"type": "string"},
                "previous_work": {"type": "string"},
            },
        },
    },
    {
        "name": "bmt_update",
        "description": "Create or resume a new XML work revision, carrying validated unchanged translations and glossary decisions from the previous work directory.",
        "inputSchema": {
            "type": "object",
            "required": ["game", "xml_path", "previous_work"],
            "properties": {
                "game": {"type": "string"},
                "xml_path": {"type": "string"},
                "previous_work": {"type": "string"},
                "new_work_dir": {"type": "string"},
                "only": {"type": "array", "items": {"type": "string", "enum": ["entity", "script", "quest", "book", "dialogue"]}},
            },
        },
    },
    {
        "name": "bmt_review_items",
        "description": "Export pending review items, import inline/file review decisions, or audit_policy to flag/enqueue accepted output violations, optionally scoped by category.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["export", "import", "audit_policy"]},
                "file_path": {"type": "string"},
                "items": {"type": "array", "items": {"type": "object"}},
                "limit": {"type": "integer"},
                "offset": {"type": "integer"},
                "rule": {"type": "string"},
                "enqueue": {"type": "boolean"},
                "only": {"type": "array", "items": {"type": "string", "enum": ["entity", "script", "quest", "book", "dialogue"]}},
            },
        },
    },
    {
        "name": "bmt_glossary_review",
        "description": "Inspect or approve/resolve glossary conflicts or component decisions.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["term", "component"]},
                "action": {"type": "string"},
                "issue_id": {"type": "string"},
                "component_id": {"type": "string"},
                "translation": {"type": "string"},
                "forms": {"type": "array", "items": {"type": "string"}},
                "author": {"type": "string"},
                "reason": {"type": "string"},
            },
        },
    },
    {
        "name": "bmt_verify_output",
        "description": "Verify out/*.json chunks and optional final output XML for the active project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "xml_path": {"type": "string"},
                "output_path": {"type": "string"},
            },
        },
    },
    {
        "name": "bmt_task_submit",
        "description": "Submit a task response JSON object inline or by path (idempotent when op_id is set).",
        "inputSchema": {
            "type": "object",
            "required": ["task_id"],
            "properties": {
                "task_id": {"type": "string"},
                "response": {"type": "object"},
                "translations": {"type": "object"},
                "response_path": {"type": "string"},
                "worker": {"type": "string"},
                "op_id": {"type": "string"},
                "next": {"type": "boolean"},
                "compact_ack": {"type": "boolean"},
                "only": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "name": "bmt_operation_status",
        "description": "Look up the persisted outcome of an idempotent submit op_id.",
        "inputSchema": {
            "type": "object",
            "required": ["op_id"],
            "properties": {"op_id": {"type": "string"}},
        },
    },
    {
        "name": "bmt_finalize",
        "description": "Validate and assemble final translated XML (refuses incomplete projects unless allow_partial=true; supports dry_run).",
        "inputSchema": {
            "type": "object",
            "required": ["xml_path", "output_path"],
            "properties": {
                "xml_path": {"type": "string"},
                "output_path": {"type": "string"},
                "dry_run": {"type": "boolean"},
                "allow_partial": {"type": "boolean"},
                "verify": {"type": "boolean"},
            },
        },
    },
    {
        "name": "bmt_server_restart",
        "description": "Reply, then re-execute this MCP process while keeping its stdio connection open.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]

_TOOL_TO_METHOD: dict[str, str] = {
    "bmt_engine_info": "engine.info",
    "bmt_project_inspect": "project.inspect",
    "bmt_work_discover": "project.discover",
    "bmt_project_open": "project.open",
    "bmt_project_start": "project.start",
    "bmt_project_extend_scope": "project.extend_scope",
    "bmt_project_close": "project.close",
    "bmt_progress": "progress",
    "bmt_doctor": "doctor",
    "bmt_estimate": "estimate",
    "bmt_update_preview": "update.preview",
    "bmt_update": "update.apply",
    "bmt_glossary_lookup": "glossary.lookup",
    "bmt_glossary_review": "glossary.review",
    "bmt_review_items": "review.items",
    "bmt_verify_output": "verify.output",
    "bmt_task_next": "task.next",
    "bmt_task_submit": "task.submit",
    "bmt_operation_status": "operation.status",
    "bmt_finalize": "finalize",
}


class McpStdioServer:
    """Thin JSON-RPC 2.0 MCP adapter wrapping WorkerServer in-process (zero extra deps)."""

    def __init__(
        self,
        *,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
        stderr: TextIO | None = None,
        profiles: dict[str, Any] | None = None,
        allowed_roots: list[Path] | None = None,
    ) -> None:
        self.stdin = stdin if stdin is not None else sys.stdin
        self.stdout = stdout if stdout is not None else sys.stdout
        self.stderr = stderr if stderr is not None else sys.stderr
        self.profiles = profiles or {}
        self.allowed_roots = [p.resolve() for p in (allowed_roots or [])]
        self._restart_requested = False
        self._worker_out = _CaptureIO()
        self.worker = WorkerServer(
            stdin=_EmptyIO(),
            stdout=self._worker_out,
            stderr=self.stderr,
            profiles=self.profiles,
        )

    def _emit(self, payload: dict[str, Any]) -> None:
        self.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.stdout.flush()

    def _check_paths_allowed(self, args: dict[str, Any]) -> str | None:
        if not self.allowed_roots:
            return None
        for key in (
            "work_dir", "xml_path", "response_path", "output_path", "previous_work", "file_path",
            "plugin_path", "baseline_path", "package_path", "new_work_dir", "source_path", "work_root",
        ):
            raw = args.get(key)
            if not raw:
                continue
            resolved = Path(str(raw)).resolve()
            if not any(resolved == root or root in resolved.parents for root in self.allowed_roots):
                return f"path outside allowed_roots for '{key}': {resolved} (add --allowed-root \"{resolved.parent}\")"
        for collection_key in ("localized_tables", "localized_outputs"):
            values = args.get(collection_key)
            if values is None:
                continue
            if not isinstance(values, list):
                return f"{collection_key} must be an array"
            for index, item in enumerate(values):
                if not isinstance(item, dict):
                    return f"{collection_key}[{index}] must be an object"
                for path_key in ("source_path", "output_path"):
                    raw = item.get(path_key)
                    if not raw:
                        continue
                    resolved = Path(str(raw)).resolve()
                    if not any(resolved == root or root in resolved.parents for root in self.allowed_roots):
                        return f"path outside allowed_roots for '{collection_key}[{index}].{path_key}': {resolved}"
        return None

    def _call_worker(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._worker_out.clear()
        self.worker.handle_line(json.dumps({"request_id": "mcp", "method": method, "params": params}, ensure_ascii=False))
        raw = self._worker_out.getvalue().strip()
        return json.loads(raw) if raw else {"ok": False, "error": {"code": "internal_error", "message": "empty worker response"}}

    def _resume_project(self, args: dict[str, Any]) -> dict[str, Any]:
        discovery_args = {
            key: args[key]
            for key in ("game", "source_path", "source_kind", "work_root")
            if key in args
        }
        work_root = str(discovery_args.get("work_root") or "").strip() or str(self.worker._default_work_root())
        path_err = self._check_paths_allowed({"work_root": work_root})
        if path_err:
            return {"request_id": "mcp", "ok": False, "error": {"code": "forbidden_path", "message": path_err}}
        discovery_args["work_root"] = work_root

        discovery_response = self._call_worker("project.discover", discovery_args)
        if not discovery_response.get("ok"):
            return discovery_response

        discovery = discovery_response.get("result")
        if not isinstance(discovery, dict):
            return {"request_id": "mcp", "ok": False, "error": {"code": "internal_error", "message": "project.discover returned no result"}}

        path_err = self._check_paths_allowed({"work_root": discovery.get("work_root", "")})
        if path_err:
            return {"request_id": "mcp", "ok": False, "error": {"code": "forbidden_path", "message": path_err}}

        if discovery.get("status") != "resume_project":
            return {
                "request_id": "mcp",
                "ok": True,
                "session_id": discovery_response.get("session_id"),
                "generation": discovery_response.get("generation", 0),
                "result": {"status": discovery.get("status"), "opened": False, "discovery": discovery},
            }

        resume_work_dir = str(discovery.get("resume_work_dir") or "").strip()
        if not resume_work_dir:
            return {"request_id": "mcp", "ok": False, "error": {"code": "internal_error", "message": "project.discover returned no resume_work_dir"}}
        path_err = self._check_paths_allowed({"work_dir": resume_work_dir})
        if path_err:
            return {"request_id": "mcp", "ok": False, "error": {"code": "forbidden_path", "message": path_err}}

        open_args: dict[str, Any] = {
            "work_dir": resume_work_dir,
            "game": args["game"],
            "read_only": bool(args.get("read_only", False)),
        }
        if str(args["source_kind"]).strip().casefold() == "xml":
            open_args["xml_path"] = args["source_path"]
        if "only" in args:
            open_args["only"] = args["only"]

        project_response = self._call_worker("project.open", open_args)
        if not project_response.get("ok"):
            return project_response

        doctor_response = self._call_worker("doctor", {"game": args["game"]})
        if not doctor_response.get("ok"):
            return doctor_response

        progress_args = {"only": args["only"]} if "only" in args else {}
        progress_response = self._call_worker("progress", progress_args)
        if not progress_response.get("ok"):
            return progress_response

        return {
            "request_id": "mcp",
            "ok": True,
            "session_id": progress_response.get("session_id"),
            "generation": progress_response.get("generation", 0),
            "result": {
                "status": "resumed",
                "opened": True,
                "discovery": discovery,
                "project": project_response.get("result"),
                "doctor": doctor_response.get("result"),
                "progress": progress_response.get("result"),
            },
        }

    def handle_line(self, line: str) -> None:
        raw = line.strip()
        if not raw:
            return
        try:
            msg = json.loads(raw)
        except ValueError as exc:
            self._emit({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}})
            return
        if not isinstance(msg, dict):
            self._emit({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}})
            return

        msg_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        # Notifications carry no id and expect no reply.
        if msg_id is None:
            return

        if method == "initialize":
            self._emit({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": SERVER_INFO,
                },
            })
            return

        if method == "ping":
            self._emit({"jsonrpc": "2.0", "id": msg_id, "result": {}})
            return

        if method == "tools/list":
            self._emit({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}})
            return

        if method == "tools/call":
            name = str(params.get("name") or "")
            args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            if name == "bmt_server_restart":
                self._restart_requested = True
                self._emit({
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "isError": False,
                        "content": [{
                            "type": "text",
                            "text": json.dumps({
                                "request_id": "mcp",
                                "ok": True,
                                "result": {"restart_requested": True, "project_session_reset": True},
                            }),
                        }],
                    },
                })
                return
            w_method = _TOOL_TO_METHOD.get(name)
            if name != "bmt_resume" and w_method is None:
                self._emit({"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32602, "message": f"Unknown tool: {name}"}})
                return

            path_err = self._check_paths_allowed(args)
            if path_err:
                self._emit({
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "isError": True,
                        "content": [{"type": "text", "text": json.dumps({"ok": False, "error": {"code": "forbidden_path", "message": path_err}}, ensure_ascii=False)}],
                    },
                })
                return

            if name == "bmt_resume":
                resp = self._resume_project(args)
            else:
                assert w_method is not None
                resp = self._call_worker(w_method, args)
            self._emit({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "isError": not bool(resp.get("ok")),
                    "content": [{"type": "text", "text": json.dumps(resp, ensure_ascii=False)}],
                },
            })
            return

        self._emit({"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})

    def run(self) -> int:
        try:
            for line in self.stdin:
                self.handle_line(line)
                if self._restart_requested:
                    break
        finally:
            self.worker.service.close_project()
        if self._restart_requested:
            argv = [sys.executable, *sys.argv[1:]] if getattr(sys, "frozen", False) else [sys.executable, *sys.argv]
            os.execv(sys.executable, argv)
        return 0


class _CaptureIO:
    def __init__(self) -> None:
        self._parts: list[str] = []

    def write(self, s: str) -> int:
        self._parts.append(s)
        return len(s)

    def flush(self) -> None:
        pass

    def getvalue(self) -> str:
        return "".join(self._parts)

    def clear(self) -> None:
        self._parts.clear()


class _EmptyIO:
    def __iter__(self):
        return iter(())
