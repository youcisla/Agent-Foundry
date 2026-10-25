"""MCP stdio server: ten tools, read-only skill resources, and a worker pool.

Implements JSON-RPC 2.0 over stdin/stdout with no extra dependencies. Every
advertised capability is implemented here:

- tools: the ten tools below; plan and execute declare an outputSchema derived
  from their pydantic models and return structuredContent.
- resources: read-only skill bodies for the installed skills.
- notifications: progress for tools/call requests that carry a progressToken,
  and cancellation handling that answers the cancelled request instead of
  leaving the client waiting.

Tool calls run on a small bounded worker pool so a slow paid call cannot block
reads such as ping, tools/list, or resources/list. See
docs/adr-0002-mcp-operability.md for the design decision.
"""

from __future__ import annotations

import json
import queue
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import __version__
from .config import LOG_DB_PATH, Config
from .executor import execute as execute_skill
from .executor import invocation_options
from .indexer import get_index_cached, read_index
from .models import ExecuteRequest, ExecuteResponse, PlanResponse
from .planner import _bounded_limit, rank_skills

PROTOCOL_VERSION = "2025-06-18"
SERVER_VERSION = __version__

# Bounded concurrency: at most QUEUE_SIZE tool calls may wait and
# WORKER_COUNT run at once. Beyond that the server answers an overload error
# instead of growing threads without limit.
WORKER_COUNT = 2
QUEUE_SIZE = 16

CANCELLED_CODE = -32800
RESOURCE_NOT_FOUND_CODE = -32002

INSTALL_COMMAND = "npx --yes --package @youcisla/agent-foundry agent-foundry-install"
CONTENT_MISSING_MESSAGE = (
    "No skill content installed: the skill index has only the virtual "
    "fallback. Install skill content, then rebuild the index: " + INSTALL_COMMAND
)


def _annotations(
    title: str,
    *,
    read_only: bool = True,
    idempotent: bool = True,
    open_world: bool = False,
) -> dict[str, Any]:
    """Standard MCP tool hints. Destructive is always false for this server."""
    return {
        "title": title,
        "readOnlyHint": read_only,
        "destructiveHint": False,
        "idempotentHint": idempotent,
        "openWorldHint": open_world,
    }


TOOLS = [
    {
        "name": "plan",
        "description": "Use when: you need ranked skill candidates for a prompt before execution. Do not use when: the skill id is already known. Returns: prompt, ranked results, and total_available.",
        "annotations": _annotations("Plan skills"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string"},
                "max_results": {"type": "integer", "default": 5},
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
    },
    {
        "name": "execute",
        "description": "Use when: run one selected skill against a prompt. Do not use when: still choosing a skill; call plan first. Returns: output, model, token and cost fields, trace_digest, schema state, and failure_kind.",
        "annotations": _annotations(
            "Execute skill", read_only=False, idempotent=False, open_world=True
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "skill_id": {"type": "string"},
                "prompt": {"type": "string"},
                "model": {"type": "string"},
                "fallback_models": {"type": "array", "items": {"type": "string"}},
                "output_schema": {"type": "object"},
                "verifier": {
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string"},
                        "spec": {"type": "object"},
                    },
                },
                "seed": {"type": "integer"},
                "temperature": {"type": "number"},
            },
            "required": ["skill_id", "prompt"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_skills",
        "description": "Use when: browse the installed skill catalog. Do not use when: you need a full skill body; use get_skill. Returns: id, name, category, and description per skill.",
        "annotations": _annotations("List skills"),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "search_skills",
        "description": "Use when: find skills by text, tag, or category. Do not use when: listing the whole catalog. Returns: matching skill summaries, capped by limit.",
        "annotations": _annotations("Search skills"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "category": {"type": "string", "enum": ["core", "optional"]},
                "limit": {"type": "integer", "default": 20},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_skill",
        "description": "Use when: load the full SKILL.md for one selected skill. Do not use when: you only need metadata. Returns: the full body text or an error.",
        "annotations": _annotations("Get skill"),
        "inputSchema": {
            "type": "object",
            "properties": {"skill_id": {"type": "string"}},
            "required": ["skill_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "verify_skills",
        "description": "Use when: check the installed manifest, signature, and file hashes. Do not use when: judging skill content quality. Returns: ok flag, errors, mismatched entries, and missing files.",
        "annotations": _annotations("Verify skills"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {"type": "string"},
                "strict": {"type": "boolean", "default": True},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "check_action",
        "description": "Use when: classify a shell, file, network, or text action before acting. Do not use when: executing the action. Returns: decision allow|confirm|deny, rule_id, receipt_hash, and a prefix_rule suggestion for one safe shell segment.",
        "annotations": _annotations("Check action"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["shell", "file_write", "text", "network"],
                },
                "value": {"type": "string"},
                "context": {"type": "object"},
            },
            "required": ["kind", "value"],
            "additionalProperties": False,
        },
    },
    {
        "name": "runtime_status",
        "description": "Use when: inspect runtime config, index state, and model routing. Do not use when: reading execution history. Returns: version, default model, index state, and skill count.",
        "annotations": _annotations("Runtime status"),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "execution_history",
        "description": "Use when: inspect recent runs without full output bodies. Do not use when: you need complete output text; use output_ref. Returns: bounded execution records.",
        "annotations": _annotations("Execution history"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "skill_id": {"type": "string"},
                "limit": {"type": "integer", "default": 20},
                "offset": {"type": "integer", "default": 0},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list_models",
        "description": "Use when: inspect the model catalog, capabilities, and default. Do not use when: routing a specific skill. Returns: the default model and entries with context window, capabilities, source, and status.",
        "annotations": _annotations("List models"),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
]

# outputSchema for tools whose structuredContent is a pydantic model dump.
# One contract: the model is the source, there is no hand-written duplicate.
STRUCTURED_OUTPUT_MODELS: dict[str, Any] = {
    "plan": PlanResponse,
    "execute": ExecuteResponse,
}
OUTPUT_SCHEMAS: dict[str, dict[str, Any]] = {
    name: model.model_json_schema() for name, model in STRUCTURED_OUTPUT_MODELS.items()
}
for _tool in TOOLS:
    if _tool["name"] in OUTPUT_SCHEMAS:
        _tool["outputSchema"] = OUTPUT_SCHEMAS[_tool["name"]]


def _tool_schema(name: str) -> dict[str, Any] | None:
    for tool in TOOLS:
        if tool["name"] == name:
            return tool["inputSchema"]
    return None


def _tool_output_schema(name: str) -> dict[str, Any] | None:
    return OUTPUT_SCHEMAS.get(name)


def _text(value: Any) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}


def _result(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _weights(db_path: Path) -> dict[str, float]:
    try:
        from .logging_db import get_skill_weights

        return get_skill_weights(db_path)
    except Exception:
        return {}


class McpServer:
    def __init__(
        self,
        cfg: Config | None = None,
        db_path: Path | None = None,
        emit: Callable[[dict[str, Any]], None] | None = None,
    ):
        self.cfg = cfg or Config.load()
        self.db_path = db_path or LOG_DB_PATH
        self._emit = emit
        self._write_lock = threading.Lock()
        self._active: dict[Any, threading.Event] = {}
        self._responded: set[Any] = set()
        self._state_lock = threading.Lock()

    # ----- transport helpers -----

    def set_emitter(self, emit: Callable[[dict[str, Any]], None]) -> None:
        self._emit = emit

    def _send(self, payload: dict[str, Any]) -> None:
        if self._emit is None:
            return
        with self._write_lock:
            self._emit(payload)

    def respond_once(self, msg_id: Any, response: dict[str, Any]) -> bool:
        """Write a response unless it was already answered (for example cancelled)."""
        with self._state_lock:
            if msg_id in self._responded:
                return False
            self._responded.add(msg_id)
        self._send(response)
        return True

    def cancel(self, request_id: Any) -> bool:
        """Mark a request cancelled and answer it immediately.

        A blocking provider call cannot be interrupted, but the client must not
        wait for it: the cancelled response is written here and the late worker
        result is dropped by respond_once().
        """
        with self._state_lock:
            event = self._active.get(request_id)
            if event is None:
                return False
            event.set()
            if request_id in self._responded:
                return True
            self._responded.add(request_id)
        self._send(_error(request_id, CANCELLED_CODE, "request cancelled"))
        return True

    def _progress(
        self,
        token: Any,
        progress: int,
        total: int,
        message: str,
    ) -> None:
        if token is None or self._emit is None:
            return
        self._send(
            {
                "jsonrpc": "2.0",
                "method": "notifications/progress",
                "params": {
                    "progressToken": token,
                    "progress": progress,
                    "total": total,
                    "message": message,
                },
            }
        )

    # ----- index and resources -----

    def _index(self):
        index_path = Path(self.cfg.core.index_path).expanduser()
        idx = get_index_cached(
            index_path,
            ttl_seconds=self.cfg.core.index_cache_ttl_seconds,
        )
        if idx is None:
            idx = read_index(index_path)
        if idx is None:
            raise RuntimeError("No skill index. Run agent-foundry index first.")
        return idx

    def _resource_entries(self) -> list[dict[str, Any]]:
        try:
            idx = self._index()
        except RuntimeError:
            return []
        entries = []
        for skill in idx.skills:
            if skill.is_fallback:
                continue
            entries.append(
                {
                    "uri": f"skill://{skill.id}",
                    "name": skill.id,
                    "title": skill.name,
                    "description": skill.description[:200],
                    "mimeType": "text/markdown",
                }
            )
        return entries

    def _read_resource(self, uri: Any) -> dict[str, Any] | None:
        if not isinstance(uri, str) or not uri.startswith("skill://"):
            return None
        skill_id = uri[len("skill://") :]
        idx = self._index()
        path = idx.skill_paths.get(skill_id)
        if not path or path.startswith("__virtual__:"):
            return None
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "text/markdown",
                    "text": Path(path).read_text(encoding="utf-8"),
                }
            ]
        }

    # ----- tools -----

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Legacy content-block result, kept for direct callers and old clients.

        The protocol handler uses _tool_payload() so it can also attach
        structuredContent for plan/execute without re-parsing text.
        """
        return _text(self._tool_payload(name, arguments))

    def _tool_payload(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name == "plan":
            idx = self._index()
            if all(skill.is_fallback for skill in idx.skills):
                raise RuntimeError(CONTENT_MISSING_MESSAGE)
            prompt = str(arguments.get("prompt", ""))
            max_results = int(arguments.get("max_results", 5))
            ranked = rank_skills(
                prompt,
                idx,
                self.cfg.planner,
                weights=_weights(self.db_path),
                rerank_model=(
                    self.cfg.core.default_llm if self.cfg.planner.rerank_enabled else None
                ),
                limit=_bounded_limit(max_results),
            )
            return {
                "prompt": prompt,
                "results": [r.model_dump() for r in ranked],
                "total_available": len(idx.skills),
            }

        if name == "execute":
            idx = self._index()
            req = ExecuteRequest(
                skill_id=str(arguments["skill_id"]),
                prompt=str(arguments["prompt"]),
                model=arguments.get("model"),
                fallback_models=arguments.get("fallback_models"),
                output_schema=arguments.get("output_schema"),
                verifier=arguments.get("verifier"),
                seed=arguments.get("seed"),
                temperature=arguments.get("temperature"),
            )
            resp = execute_skill(
                req,
                model=req.model or self.cfg.core.default_llm,
                skill_paths=idx.skill_paths,
                db_path=self.db_path,
                skill_hashes={s.id: s.sha256 for s in idx.skills},
                timeout_seconds=self.cfg.core.executor_timeout_seconds,
                max_tokens=self.cfg.core.executor_max_tokens,
                retries=self.cfg.core.executor_retries,
                policy_mode=self.cfg.core.policy_mode,
                fallback_models=self.cfg.core.fallback_llms,
                attest_manifest=Path(self.cfg.core.skills_dir).expanduser()
                / ".agent-foundry-installed.json",
                attest_key_path=Path(self.cfg.core.attest_key_path).expanduser(),
                attest_strict=self.cfg.core.attest_strict,
                options=invocation_options(self.cfg),
            )
            return resp.model_dump()

        if name == "list_skills":
            idx = self._index()
            skills = [
                {
                    "id": s.id,
                    "name": s.name,
                    "category": s.category,
                    "description": s.description,
                    "source": s.source,
                    "status": s.status,
                    "contract_status": s.contract_status,
                    "extracted_at": s.extracted_at,
                }
                for s in idx.skills
                if not s.is_fallback
            ]
            return {"skills": skills, "count": len(skills)}

        if name == "search_skills":
            idx = self._index()
            query = str(arguments.get("query", "")).lower().strip()
            category = arguments.get("category")
            limit = max(1, min(int(arguments.get("limit", 20)), 100))
            matches = []
            for s in idx.skills:
                if s.is_fallback or (category and s.category != category):
                    continue
                haystack = " ".join([s.id, s.name, s.description, *s.tags]).lower()
                if query in haystack:
                    matches.append(
                        {
                            "id": s.id,
                            "name": s.name,
                            "category": s.category,
                            "description": s.description,
                            "tags": s.tags,
                        }
                    )
            return {
                "query": query,
                "skills": matches[:limit],
                "count": len(matches[:limit]),
                "total_matches": len(matches),
            }

        if name == "get_skill":
            idx = self._index()
            skill_id = str(arguments["skill_id"])
            path = idx.skill_paths.get(skill_id)
            if not path or path.startswith("__virtual__:"):
                raise RuntimeError(f"unknown skill: {skill_id}")
            return {
                "skill_id": skill_id,
                "content": Path(path).read_text(encoding="utf-8"),
            }

        if name == "verify_skills":
            from .attest import MANIFEST_NAME, verify_manifest

            root = Path(arguments.get("root") or self.cfg.core.skills_dir).expanduser()
            strict = bool(arguments.get("strict", True))
            result = verify_manifest(
                root / MANIFEST_NAME,
                Path(self.cfg.core.attest_key_path).expanduser(),
                root=root,
            )
            payload = result.to_dict()
            if not strict:
                # Non-strict: extra unmanaged skills do not fail verification.
                payload["ok"] = not (result.missing or result.mismatched or result.errors)
            return payload

        if name == "check_action":
            from .policy import PolicyAction, evaluate

            action = PolicyAction(
                kind=str(arguments["kind"]),
                value=str(arguments["value"]),
                context=arguments.get("context") or {},
            )
            return evaluate(action).to_dict()

        if name == "runtime_status":
            from .model_catalog import list_models as catalog

            index_path = Path(self.cfg.core.index_path).expanduser()
            real_count = 0
            fallback_only = False
            index_error = None
            try:
                idx = self._index()
                real = [s for s in idx.skills if not s.is_fallback]
                real_count = len(real)
                fallback_only = not real
            except Exception as exc:
                index_error = str(exc)
            content_state = (
                "ready" if real_count else ("missing" if index_path.exists() else "no_index")
            )
            return {
                "version": SERVER_VERSION,
                "config_path": str(self.cfg.config_path),
                "skills_dir": self.cfg.core.skills_dir,
                "index_path": str(index_path),
                "index_present": index_path.exists(),
                "index_error": index_error,
                "skill_count": real_count,
                "real_skill_count": real_count,
                "fallback_only": fallback_only,
                "content_state": content_state,
                "install_command": INSTALL_COMMAND if fallback_only else None,
                "default_model": self.cfg.core.default_llm,
                "fallback_models": self.cfg.core.fallback_llms,
                "model_catalog": catalog(),
                "policy_mode": self.cfg.core.policy_mode,
                "attest_strict": self.cfg.core.attest_strict,
                "daemon_port": self.cfg.core.daemon_port,
                "log_db": str(self.db_path),
            }

        if name == "execution_history":
            from .logging_db import list_executions

            rows = list_executions(
                self.db_path,
                skill_id=arguments.get("skill_id"),
                limit=int(arguments.get("limit", 20)),
                offset=int(arguments.get("offset", 0)),
            )
            return {"executions": rows, "count": len(rows)}

        if name == "list_models":
            from .model_catalog import list_models as catalog

            return {
                "models": catalog(),
                "default": self.cfg.core.default_llm,
                "fallbacks": self.cfg.core.fallback_llms,
            }

        raise RuntimeError(f"unknown tool: {name}")

    # ----- protocol -----

    def handle(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(msg, dict):
            return _error(None, -32600, "invalid request: expected a JSON object")
        method = msg.get("method")
        if not isinstance(method, str) or not method:
            return _error(
                msg.get("id") if isinstance(msg.get("id"), (str, int, type(None))) else None,
                -32600,
                "invalid request: method must be a string",
            )
        msg_id = msg.get("id")
        is_notification = "id" not in msg

        if method == "initialize":
            if is_notification:
                return None
            return _result(msg_id, self._initialize_result())
        if method in ("notifications/initialized", "initialized"):
            return None
        if method == "ping":
            return None if is_notification else _result(msg_id, {})
        if method == "tools/list":
            return None if is_notification else _result(msg_id, {"tools": TOOLS})
        if method == "tools/call":
            if is_notification:
                return None
            return self._handle_tool_call(msg_id, msg.get("params"))
        if method == "resources/list":
            if is_notification:
                return None
            return _result(msg_id, {"resources": self._resource_entries()})
        if method == "resources/read":
            if is_notification:
                return None
            params = msg.get("params")
            uri = params.get("uri") if isinstance(params, dict) else None
            payload = self._read_resource(uri)
            if payload is None:
                return _error(
                    msg_id,
                    RESOURCE_NOT_FOUND_CODE,
                    f"resource not found: {uri!r}",
                )
            return _result(msg_id, payload)
        if method == "notifications/cancelled":
            params = msg.get("params")
            request_id = params.get("requestId") if isinstance(params, dict) else None
            self.cancel(request_id)
            return None
        return _error(msg_id, -32601, f"method not found: {method}")

    def _initialize_result(self) -> dict[str, Any]:
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {
                "tools": {"listChanged": False},
                "resources": {"subscribe": False, "listChanged": False},
            },
            "serverInfo": {"name": "agent-foundry", "version": SERVER_VERSION},
        }

    def _handle_tool_call(self, msg_id: Any, params: Any) -> dict[str, Any] | None:
        if not isinstance(params, dict):
            return _error(msg_id, -32602, "invalid params: expected an object")
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(name, str) or not name:
            return _error(msg_id, -32602, "invalid params: tool name is required")
        if not isinstance(arguments, dict):
            return _error(msg_id, -32602, "invalid params: arguments must be an object")
        schema = _tool_schema(name)
        if schema is None:
            return _error(msg_id, -32602, f"unknown tool: {name}")
        from .executor import schema_errors

        errors = schema_errors(arguments, schema)
        if errors:
            return _result(
                msg_id,
                {
                    "content": [{"type": "text", "text": "; ".join(errors[:5])}],
                    "isError": True,
                },
            )

        meta = params.get("_meta")
        progress_token = meta.get("progressToken") if isinstance(meta, dict) else None
        cancel_event = threading.Event()
        with self._state_lock:
            self._active[msg_id] = cancel_event
            self._responded.discard(msg_id)
        try:
            self._progress(progress_token, 0, 2, f"running {name}")
            payload = self._tool_payload(name, arguments)
            self._progress(progress_token, 2, 2, f"finished {name}")
        except Exception as exc:
            return _result(
                msg_id,
                {"content": [{"type": "text", "text": str(exc)}], "isError": True},
            )
        finally:
            with self._state_lock:
                self._active.pop(msg_id, None)
        result: dict[str, Any] = _text(payload)
        if name in OUTPUT_SCHEMAS:
            result["structuredContent"] = payload
            result["isError"] = False
        return _result(msg_id, result)


def _serve(server: McpServer, stdin, stdout) -> None:
    """Read JSON-RPC lines from stdin; run tool calls on a bounded worker pool."""
    write_lock = threading.Lock()

    def emit(payload: dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False)
        with write_lock:
            stdout.write(data + "\n")
            stdout.flush()

    server.set_emitter(emit)
    work: queue.Queue = queue.Queue(maxsize=QUEUE_SIZE)

    def worker() -> None:
        while True:
            msg = work.get()
            if msg is None:
                return
            try:
                response = server.handle(msg)
            except Exception as exc:  # never kill a worker on one bad request
                response = _error(msg.get("id"), -32603, f"internal error: {exc}")
            if response is not None:
                server.respond_once(msg.get("id"), response)

    workers = [
        threading.Thread(target=worker, name=f"mcp-worker-{i}", daemon=True)
        for i in range(WORKER_COUNT)
    ]
    for thread in workers:
        thread.start()
    try:
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                emit(_error(None, -32700, "parse error: invalid JSON"))
                continue
            if isinstance(msg, dict) and msg.get("method") == "notifications/cancelled":
                params = msg.get("params")
                request_id = params.get("requestId") if isinstance(params, dict) else None
                # A notification for a finished request is a no-op.
                server.cancel(request_id)
                continue
            if isinstance(msg, dict) and msg.get("method") == "tools/call" and "id" in msg:
                try:
                    work.put_nowait(msg)
                except queue.Full:
                    emit(
                        _error(
                            msg.get("id"),
                            -32000,
                            "server overloaded: tool-call queue is full",
                        )
                    )
                continue
            response = server.handle(msg)
            if response is not None:
                server.respond_once(msg.get("id"), response)
    finally:
        for _ in workers:
            work.put(None)
        for thread in workers:
            thread.join(timeout=5)


def run_stdio(cfg: Config | None = None) -> None:
    """Serve MCP over stdin/stdout until EOF."""
    server = McpServer(cfg)
    _serve(server, sys.stdin, sys.stdout)
