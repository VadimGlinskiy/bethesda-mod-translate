# Worker Protocol (`contracts/worker`, v1.0)

Transport: **JSON Lines (UTF-8)** over `stdin` / `stdout`.
Diagnostics: **`stderr` only** (never print logs to `stdout`; never log secrets or full translations).

Launch (CWD-independent):
```powershell
python D:\Projects\skills\bethesda-mod-translate\bethesda_translate.py worker --stdio
# or portable EXE:
D:\Projects\skills\bethesda-mod-translate\dist\bethesda-translate\bethesda-translate.exe worker --stdio
```

## Request
```json
{"request_id": "req-1", "method": "engine.info", "params": {"protocol_version": "1.0"}}
```
- `MAX_LINE_BYTES`: `8 MiB`
- `request_id`: caller correlation ID (separate from repeatable `op_id`)

## Response
```json
{"request_id": "req-1", "ok": true, "session_id": "...", "generation": 1, "result": {}}
```
On error (worker stays alive for subsequent requests):
```json
{"request_id": "req-1", "ok": false, "error": {"code": "bad_request|not_found|conflict|incompatible_version|internal_error", "message": "..."}}
```

## Methods (v1.0)
- `engine.info` — protocol version, engine mode, supported games, capabilities.
- `health` — liveness, PID, active project generation, pause/cancel state.
- `project.inspect` — strictly read-only inspection (`work_dir`, optional `xml_path`, `game`).
- `project.open` — opens one active project on this session (`work_dir`, optional `xml_path`, `game`, `read_only`).
- `project.close` — closes active project and invalidates previous `generation`.
- `progress` — read-only status of the active project.
- `doctor` — read-only environment/BDD/manifest health check.
- `task.next` — delegates to in-process queue/CLI (`pack_scenes`, `inline`, `worker`).
- `task.submit` — delegates to in-process submission (`task_id`, `response_path` / `response`, `op_id`).
- `finalize` — delegates to in-process finalize (`output_path`, `dry_run`).
- `session.pause` / `session.resume` / `session.cancel` — safe-boundary session flags.
