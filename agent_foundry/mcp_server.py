"""Minimal MCP stdio server exposing ten tools: plan, execute, catalogue,
verification, policy, runtime status, history, and models.

Implements JSON-RPC 2.0 over stdin/stdout with no extra dependencies.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .config import Config, LOG_DB_PATH
from .executor import execute as execute_skill, invocation_options
from .indexer import get_index_cached
from .models import ExecuteRequest
from .planner import _bounded_limit, rank_skills

PROTOCOL_VERSION = "2025-06-18"
SERVER_VERSION = __version__

def _annotations(title: str, *, read_only: bool = True, idempotent: bool = True,
                 open_world: bool = False) -> dict[str, Any]:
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
        "annotations": _annotations("Execute skill", read_only=False,
                                    idempotent=False, open_world=True),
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
        "inputSchema": {"type": "object", "properties": {},
                        "additionalProperties": False},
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
                "kind": {"type": "string", "enum": ["shell", "file_write", "text", "network"]},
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
        "inputSchema": {"type": "object", "properties": {},
                        "additionalProperties": False},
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
        "inputSchema": {"type": "object", "properties": {},
                        "additionalProperties": False},
    },
]


class McpServer:
    def __init__(self, cfg: Config | None = None, db_path: Path | None = None):
        self.cfg = cfg or Config.load()
        self.db_path = db_path or LOG_DB_PATH

    def _index(self):
        idx = get_index_cached(Path(self.cfg.core.index_path).expanduser(),
                               ttl_seconds=self.cfg.core.index_cache_ttl_seconds)
        if idx is None:
            raise RuntimeError("No skill index. Run `agent-foundry index` first.")
        return idx

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name == "plan":
            idx = self._index()
            prompt = str(arguments.get("prompt", ""))
            max_results = int(arguments.get("max_results", 5))
            ranked = rank_skills(prompt, idx, self.cfg.planner,
                                 weights=_weights(self.db_path),
                                 rerank_model=(self.cfg.core.default_llm
                                               if self.cfg.planner.rerank_enabled else None),
                                 limit=_bounded_limit(max_results))
            result = {
                "prompt": prompt,
                "results": [r.model_dump() for r in ranked],
                "total_available": len(idx.skills),
            }
            return _text(result)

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
                req, model=req.model or self.cfg.core.default_llm,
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
            return _text(resp.model_dump())

        if name == "list_skills":
            idx = self._index()
            skills = [
                {"id": s.id, "name": s.name, "category": s.category,
                 "description": s.description, "source": s.source,
                 "status": s.status, "contract_status": s.contract_status,
                 "extracted_at": s.extracted_at}
                for s in idx.skills if not s.is_fallback
            ]
            return _text({"skills": skills, "count": len(skills)})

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
                    matches.append({"id": s.id, "name": s.name,
                                    "category": s.category,
                                    "description": s.description, "tags": s.tags})
            return _text({"query": query, "skills": matches[:limit],
                          "count": len(matches[:limit]), "total_matches": len(matches)})

        if name == "get_skill":
            idx = self._index()
            skill_id = str(arguments["skill_id"])
            path = idx.skill_paths.get(skill_id)
            if not path or path.startswith("__virtual__:"):
                raise RuntimeError(f"unknown skill: {skill_id}")
            return _text({"skill_id": skill_id,
                          "content": Path(path).read_text(encoding="utf-8")})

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
                payload["ok"] = not (result.missing or result.mismatched
                                     or result.errors)
            return _text(payload)

        if name == "check_action":
            from .policy import PolicyAction, evaluate
            action = PolicyAction(
                kind=str(arguments["kind"]),
                value=str(arguments["value"]),
                context=arguments.get("context") or {},
            )
            return _text(evaluate(action).to_dict())

        if name == "runtime_status":
            from .model_catalog import list_models as catalog
            index_path = Path(self.cfg.core.index_path).expanduser()
            skill_count = 0
            index_error = None
            try:
                skill_count = len([s for s in self._index().skills if not s.is_fallback])
            except Exception as exc:
                index_error = str(exc)
            return _text({
                "version": SERVER_VERSION,
                "config_path": str(self.cfg.config_path),
                "skills_dir": self.cfg.core.skills_dir,
                "index_path": str(index_path),
                "index_present": index_path.exists(),
                "index_error": index_error,
                "skill_count": skill_count,
                "default_model": self.cfg.core.default_llm,
                "fallback_models": self.cfg.core.fallback_llms,
                "model_catalog": catalog(),
                "policy_mode": self.cfg.core.policy_mode,
                "attest_strict": self.cfg.core.attest_strict,
                "daemon_port": self.cfg.core.daemon_port,
                "log_db": str(self.db_path),
            })

        if name == "execution_history":
            from .logging_db import list_executions
            rows = list_executions(
                self.db_path,
                skill_id=arguments.get("skill_id"),
                limit=int(arguments.get("limit", 20)),
                offset=int(arguments.get("offset", 0)),
            )
            return _text({"executions": rows, "count": len(rows)})

        if name == "list_models":
            from .model_catalog import list_models as catalog
            return _text({"models": catalog(),
                          "default": self.cfg.core.default_llm,
                          "fallbacks": self.cfg.core.fallback_llms})

        raise RuntimeError(f"unknown tool: {name}")

    def handle(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(msg, dict):
            return _error(None, -32600,
                          "invalid request: expected a JSON object")
        method = msg.get("method")
        if not isinstance(method, str) or not method:
            return _error(msg.get("id") if isinstance(msg.get("id"), (str, int, type(None)))
                          else None, -32600,
                          "invalid request: method must be a string")
        msg_id = msg.get("id")
        is_notification = "id" not in msg

        if method == "initialize":
            if is_notification:
                return None
            return _result(msg_id, {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "agent-foundry", "version": SERVER_VERSION},
            })
        if method in ("notifications/initialized", "initialized"):
            return None
        if method == "ping":
            return None if is_notification else _result(msg_id, {})
        if method == "tools/list":
            return None if is_notification else _result(msg_id, {"tools": TOOLS})
        if method == "tools/call":
            if is_notification:
                return None
            params = msg.get("params")
            if not isinstance(params, dict):
                return _error(msg_id, -32602,
                              "invalid params: expected an object")
            name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(name, str) or not name:
                return _error(msg_id, -32602,
                              "invalid params: tool name is required")
            if not isinstance(arguments, dict):
                return _error(msg_id, -32602,
                              "invalid params: arguments must be an object")
            schema = _tool_schema(name)
            if schema is None:
                return _error(msg_id, -32602, f"unknown tool: {name}")
            from .executor import schema_errors
            errors = schema_errors(arguments, schema)
            if errors:
                return _result(msg_id, {
                    "content": [{"type": "text",
                                 "text": "; ".join(errors[:5])}],
                    "isError": True,
                })
            try:
                payload = self.call_tool(name, arguments)
                return _result(msg_id, payload)
            except Exception as exc:
                return _result(msg_id, {"content": [{"type": "text", "text": str(exc)}],
                                        "isError": True})
        return _error(msg_id, -32601, f"method not found: {method}")


def _tool_schema(name: str) -> dict[str, Any] | None:
    for tool in TOOLS:
        if tool["name"] == name:
            return tool["inputSchema"]
    return None


def _weights(db_path: Path) -> dict[str, float]:
    try:
        from .logging_db import get_skill_weights
        return get_skill_weights(db_path)
    except Exception:
        return {}


def _text(value: Any) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}


def _result(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id,
            "error": {"code": code, "message": message}}


def run_stdio(cfg: Config | None = None) -> None:
    """Serve MCP over stdin/stdout until EOF."""
    server = McpServer(cfg)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            sys.stdout.write(json.dumps(
                _error(None, -32700, "parse error: invalid JSON")) + "\n")
            sys.stdout.flush()
            continue
        response = server.handle(msg)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
