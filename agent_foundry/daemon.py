"""FastAPI daemon: /health, /index, /plan, /execute, /loop, /events (SSE), /site-data.

Outcome contract (N08): responses keep their existing fields and add
`failure_kind`, `request_id`, and `retryable`; a failed model result is
returned with its mapped HTTP status (see agent_foundry.errors and
docs/outcome-contract.md) instead of 200 + success=false. Every response carries
an X-Request-Id header, and the daemon answers 503 + Retry-After when
`daemon_max_concurrency` is exceeded.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__, errors
from .attest import MANIFEST_NAME
from .config import LOG_DB_PATH, Config
from .executor import execute as executor_run
from .executor import invocation_options
from .indexer import (
    build_index,
    get_index_cached,
    invalidate_cache,
    read_index,
    write_index,
)
from .local_auth import (
    bearer_token,
    config_fingerprint,
    dev_endpoints_enabled,
    host_allowed,
    origin_allowed,
    token_matches,
)
from .logging_db import (
    approve_instinct,
    count_executions,
    engram_lookup,
    get_loop_session,
    get_skill_weights,
    learn,
    list_instincts,
    repair_stale_sessions,
    set_feedback,
)
from .loop import resume_loop, run_loop
from .models import (
    ExecuteRequest,
    FeedbackRequest,
    IndexResponse,
    LearnResponse,
    LoopRequest,
    LoopResumeRequest,
    PlanRequest,
)

# Repo + generated web assets (used by the live-update SSE endpoint for local dev).
_REPO = Path(__file__).resolve().parent.parent
_WEB = _REPO / "web"


def _site_signature() -> str:
    """A cheap fingerprint of the skill/agent sources so the SSE loop can detect edits."""
    parts = []
    for base in ("skills", "agents"):
        d = _REPO / base
        if not d.exists():
            continue
        for f in sorted(d.rglob("*.md")):
            try:
                parts.append(f"{f.relative_to(_REPO)}:{int(f.stat().st_mtime)}")
            except OSError:
                continue
    return "|".join(parts)


def _new_request_id() -> str:
    return uuid.uuid4().hex[:16]


def _rid(request: Request) -> str:
    return getattr(request.state, "request_id", "") or _new_request_id()


def _failure(
    kind: str,
    request_id: str,
    message: str | None = None,
    *,
    payload: dict[str, Any] | None = None,
    status: int | None = None,
) -> JSONResponse:
    """Additive failure envelope with the mapped HTTP status."""
    code = errors.status_for(kind) if status is None else int(status)
    body: dict[str, Any] = dict(payload or {})
    envelope = errors.error_envelope(kind, request_id, message or body.get("error"))
    body.update(envelope)
    body["failure_kind"] = kind
    body["request_id"] = request_id
    body["success"] = False
    headers = {"X-Request-Id": request_id}
    if code == 503:
        headers["Retry-After"] = "1"
    return JSONResponse(body, status_code=code, headers=headers)


def _finalize(result: Any, request_id: str) -> dict[str, Any] | JSONResponse:
    """Turn an executor/loop reply into either 200 or its mapped failure status."""
    payload = result.model_dump() if hasattr(result, "model_dump") else dict(result)
    payload["request_id"] = request_id
    payload.setdefault("retryable", False)
    if payload.get("success") is False:
        kind = payload.get("failure_kind") or "internal"
        return _failure(kind, request_id, payload.get("error"), payload=payload)
    return payload


def _content_state(cfg: Config) -> dict[str, Any]:
    """Content truth: the runtime is content-free until an installer seeds skills."""
    state: dict[str, Any] = {
        "index_present": False,
        "index_ready": False,
        "skill_count": 0,
        "real_skill_count": 0,
        "fallback_only": False,
        "content_state": "no_index",
    }
    try:
        idx_path = Path(cfg.core.index_path).expanduser()
        state["index_present"] = idx_path.exists()
        if idx_path.exists():
            idx = read_index(idx_path)
            if idx is not None:
                real = [s for s in idx.skills if not s.is_fallback]
                state["index_ready"] = True
                state["skill_count"] = len(idx.skills)
                state["real_skill_count"] = len(real)
                state["fallback_only"] = not real
                state["content_state"] = "ready" if real else "missing"
    except Exception:
        pass
    return state


class Backpressure(Exception):
    """Raised when `daemon_max_concurrency` in-flight work is exceeded."""

    def __init__(self, limit: int):
        super().__init__(f"daemon_max_concurrency={limit} reached")
        self.limit = limit


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or Config.load()
    app = FastAPI(title="Agent Foundry", version=__version__)
    db_path = LOG_DB_PATH
    with contextlib.suppress(Exception):
        repair_stale_sessions(db_path, older_than_hours=24)

    max_concurrency = int(getattr(cfg.core, "daemon_max_concurrency", 0) or 0)
    _inflight = {"count": 0}
    _inflight_lock = threading.Lock()

    class _Inflight:
        def __enter__(self):
            with _inflight_lock:
                if max_concurrency > 0 and _inflight["count"] >= max_concurrency:
                    raise Backpressure(max_concurrency)
                _inflight["count"] += 1
                self.depth = _inflight["count"]
            return self.depth

        def __exit__(self, *exc):
            with _inflight_lock:
                _inflight["count"] = max(0, _inflight["count"] - 1)
            return False

    def _executor_options(depth: int, session_id: int | None = None) -> dict:
        return invocation_options(cfg, queue_depth=depth, session_id=session_id)

    @app.exception_handler(RequestValidationError)
    async def _validation_handler(request: Request, exc: RequestValidationError):
        details = []
        for err in exc.errors()[:5]:
            location = ".".join(str(part) for part in err.get("loc", ()))
            details.append(f"{location}: {err.get('msg', 'invalid')}")
        return _failure("invalid_request", _rid(request), "; ".join(details), status=422)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error_handler(request: Request, exc: StarletteHTTPException):
        kind = errors.kind_for_status(exc.status_code)
        detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
        response = _failure(kind, _rid(request), detail, status=exc.status_code)
        if exc.headers:
            response.headers.update(dict(exc.headers))
        return response

    # Trust boundary: loopback Host/Origin only unless remote access is
    # explicitly enabled, bearer token on every sensitive route, and the
    # browser/developer endpoints stay off outside an explicit dev session.
    @app.middleware("http")
    async def _guard(request, call_next):
        request_id = _new_request_id()
        request.state.request_id = request_id
        if not host_allowed(request.headers.get("host"), cfg):
            return _failure("invalid_request", request_id, "untrusted Host header")
        if not origin_allowed(request.headers.get("origin"), cfg):
            return _failure("policy", request_id, "untrusted Origin")
        path = request.url.path
        if path == "/health" and request.method == "GET":
            response = await call_next(request)
            response.headers["X-Request-Id"] = request_id
            return response
        if path in ("/events", "/site-data") and not dev_endpoints_enabled():
            return _failure("not_found", request_id, "developer endpoint disabled", status=404)
        token = bearer_token(request.headers.get("authorization"))
        if not token_matches(cfg, token):
            return _failure(
                "unauthorized", request_id, "missing or invalid daemon token", status=401
            )
        response = await call_next(request)
        response.headers["X-Request-Id"] = request_id
        return response

    if dev_endpoints_enabled():
        from fastapi.middleware.cors import CORSMiddleware

        app.add_middleware(
            CORSMiddleware,
            allow_origin_regex=r"^http://(localhost|127\.0\.0\.1)(:\d+)?$",
            allow_methods=["GET"],
            allow_headers=["Authorization"],
        )

    @app.get("/health")
    def health():
        content = _content_state(cfg)
        return {
            "status": "ok",
            "service": "agent-foundry",
            "version": __version__,
            "config_id": config_fingerprint(cfg),
            "index_ready": content["index_ready"],
            "skills_indexed": content["real_skill_count"],
            "content_state": content["content_state"],
            "fallback_only": content["fallback_only"],
        }

    @app.get("/site-data")
    def site_data():
        """Serve the generated data.json consumed by the reactive store (store.js)."""
        f = _WEB / "data.json"
        if not f.exists():
            raise HTTPException(
                status_code=404,
                detail="data.json not generated yet — run scripts/gen-site-data.py",
            )
        return JSONResponse(json.loads(f.read_text(encoding="utf-8")))

    @app.get("/events")
    async def events():
        """Server-Sent Events: emit a 'changed' event when skill/agent sources change."""

        async def stream():
            last = _site_signature()
            yield "event: changed\ndata: init\n\n"
            beat = 0
            while True:
                await asyncio.sleep(1.0)
                sig = _site_signature()
                if sig != last:
                    last = sig
                    yield "event: changed\ndata: update\n\n"
                else:
                    beat += 1
                    if beat >= 15:  # heartbeat keeps the connection alive
                        beat = 0
                        yield ": keep-alive\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.post("/index")
    def do_index(request: Request, strict: bool = False):
        """Rebuild the index. `?strict=true` refuses malformed/duplicate skills."""
        request_id = _rid(request)
        skills_dir = Path(cfg.core.skills_dir).expanduser()
        if not skills_dir.exists():
            return _failure(
                "invalid_request",
                request_id,
                f"skills_dir does not exist: {skills_dir}",
            )

        t0 = time.time()
        try:
            idx = build_index(skills_dir, strict=strict)
        except ValueError as exc:
            # A malformed or duplicate catalog is a refused request; strict is
            # opt-in so a lenient rebuild keeps working.
            return _failure("invalid_request", request_id, str(exc), status=422)
        out = Path(cfg.core.index_path).expanduser()
        write_index(idx, out)
        invalidate_cache(out)

        real = [s for s in idx.skills if not s.is_fallback]
        body = {
            **IndexResponse(
                total_skills=len(idx.skills),
                took_ms=(time.time() - t0) * 1000.0,
            ).model_dump(),
            "request_id": request_id,
            "real_skills": len(real),
            "fallback_only": not real,
            "warnings": list(idx.warnings),
            "skipped": len(idx.warnings),
            "strict": strict,
        }
        return JSONResponse(body)

    @app.post("/plan")
    def do_plan(req: PlanRequest, request: Request):
        request_id = _rid(request)
        index_path = Path(cfg.core.index_path).expanduser()
        idx = get_index_cached(
            index_path,
            ttl_seconds=cfg.core.index_cache_ttl_seconds,
        )
        if idx is None:
            # An index whose only entry is the virtual fallback has no stat
            # entries, so the cache validator treats it as stale. Read it
            # directly so a content-free install reports "content missing"
            # instead of "no index".
            idx = read_index(index_path)
        if idx is None:
            return _failure("index_missing", request_id, "No index. POST /index first.", status=409)
        if all(s.is_fallback for s in idx.skills):
            return _failure(
                "content_missing",
                request_id,
                "No skill content installed: the index has only the virtual "
                "fallback. Install skill content, then rebuild the index: "
                "npx --yes --package @youcisla/agent-foundry agent-foundry-install",
            )
        # Engram fast-path: if we have a high-confidence cached routing for this
        # prompt's N-gram fingerprint, use it directly. Falls through to planner
        # otherwise.
        rerank = cfg.core.default_llm if cfg.planner.rerank_enabled else None
        eg = engram_lookup(db_path, req.prompt, min_confidence=0.6)
        from .planner import plan as planner_run

        try:
            if eg and eg.get("gate_score", 1.0) >= 0.5:
                # Engram annotates the full planner result; it is not a fast path.
                full = planner_run(
                    req,
                    idx,
                    cfg.planner,
                    weights=get_skill_weights(db_path),
                    rerank_model=rerank,
                )
                return {
                    **full.model_dump(),
                    "engram_cache_hit": eg,
                    "request_id": request_id,
                    "failure_kind": None,
                    "retryable": False,
                }
            return {
                **planner_run(
                    req,
                    idx,
                    cfg.planner,
                    weights=get_skill_weights(db_path),
                    rerank_model=rerank,
                ).model_dump(),
                "request_id": request_id,
                "failure_kind": None,
                "retryable": False,
            }
        except ValueError as exc:
            return _failure("invalid_request", request_id, str(exc), status=422)

    @app.get("/engram")
    def do_engram_lookup(prompt: str):
        """Engram-style O(1) instinct lookup for a prompt."""
        hit = engram_lookup(db_path, prompt, min_confidence=0.5)
        return {"hit": hit}

    @app.post("/execute")
    def do_execute(req: ExecuteRequest, request: Request):
        request_id = _rid(request)
        index_path = Path(cfg.core.index_path).expanduser()
        idx = get_index_cached(
            index_path,
            ttl_seconds=cfg.core.index_cache_ttl_seconds,
        )
        if idx is None:
            idx = read_index(index_path)
        if idx is None:
            return _failure("index_missing", request_id, "No index. POST /index first.", status=409)
        try:
            with _Inflight() as depth:
                result = executor_run(
                    req,
                    model=req.model or cfg.core.default_llm,
                    skill_paths=idx.skill_paths,
                    db_path=db_path,
                    skill_hashes={s.id: s.sha256 for s in idx.skills},
                    timeout_seconds=cfg.core.executor_timeout_seconds,
                    max_tokens=cfg.core.executor_max_tokens,
                    retries=cfg.core.executor_retries,
                    policy_mode=cfg.core.policy_mode,
                    fallback_models=cfg.core.fallback_llms,
                    attest_manifest=Path(cfg.core.skills_dir).expanduser() / MANIFEST_NAME,
                    attest_key_path=Path(cfg.core.attest_key_path).expanduser(),
                    attest_strict=cfg.core.attest_strict,
                    options=_executor_options(depth),
                )
        except Backpressure:
            return _failure(
                "overloaded",
                request_id,
                f"daemon_max_concurrency={max_concurrency} reached; retry later",
            )
        return _finalize(result, request_id)

    @app.post("/loop")
    def do_loop(req: LoopRequest, request: Request):
        request_id = _rid(request)
        # Resolve model override if any
        model_override = req.model
        # run_loop uses cfg.core.default_llm unless model_override provided
        try:
            with _Inflight() as depth:
                result = run_loop(
                    req,
                    cfg=cfg,
                    db_path=db_path,
                    model_override=model_override,
                    queue_depth=depth,
                )
        except Backpressure:
            return _failure(
                "overloaded",
                request_id,
                f"daemon_max_concurrency={max_concurrency} reached; retry later",
            )
        return _finalize(result, request_id)

    @app.post("/loop/resume")
    def do_loop_resume(req: LoopResumeRequest, request: Request):
        request_id = _rid(request)
        try:
            result = resume_loop(req, cfg=cfg, db_path=db_path, model_override=req.model)
        except ValueError as exc:
            return _failure("invalid_request", request_id, str(exc), status=422)
        return _finalize(result, request_id)

    @app.get("/loop/{session_id}")
    def get_loop(session_id: int):
        session = get_loop_session(db_path, session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Loop session not found")
        return session

    @app.get("/stats")
    def stats():
        return {"executions": count_executions(db_path)}

    @app.post("/feedback")
    def do_feedback(req: FeedbackRequest):
        ok = set_feedback(db_path, req.execution_id, req.feedback)
        if not ok:
            raise HTTPException(status_code=404, detail="Execution not found or invalid feedback")
        return {"ok": True}

    @app.post("/learn")
    def do_learn():
        result = learn(db_path)
        return LearnResponse(
            new_instincts=result["new_instincts"],
            updated_instincts=result["updated_instincts"],
            patterns_found=result["patterns_found"],
        )

    @app.get("/instincts")
    def get_instincts(approved: bool = False):
        return {"instincts": list_instincts(db_path, approved_only=approved)}

    @app.post("/instincts/{instinct_id}/approve")
    def approve(instinct_id: int):
        ok = approve_instinct(db_path, instinct_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Instinct not found")
        return {"ok": True}

    return app
