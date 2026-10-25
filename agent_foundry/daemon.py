"""FastAPI daemon: /health, /index, /plan, /execute, /loop, /events (SSE), /site-data."""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse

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

from . import __version__
from .attest import MANIFEST_NAME
from .config import Config, LOG_DB_PATH
from .executor import execute as executor_run, invocation_options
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
    count_executions,
    log_execution,
    set_feedback,
    learn,
    list_instincts,
    approve_instinct,
    get_stats as db_stats,
    engram_lookup,
    get_skill_weights,
    get_loop_session,
    repair_stale_sessions,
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


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or Config.load()
    app = FastAPI(title="Agent Foundry", version=__version__)
    db_path = LOG_DB_PATH
    try:
        repair_stale_sessions(db_path, older_than_hours=24)
    except Exception:
        pass

    _inflight = {"count": 0}
    _inflight_lock = threading.Lock()

    class _Inflight:
        def __enter__(self):
            with _inflight_lock:
                _inflight["count"] += 1
                self.depth = _inflight["count"]
            return self.depth

        def __exit__(self, *exc):
            with _inflight_lock:
                _inflight["count"] = max(0, _inflight["count"] - 1)
            return False

    def _executor_options(depth: int, session_id: int | None = None) -> dict:
        return invocation_options(cfg, queue_depth=depth, session_id=session_id)

    # Trust boundary: loopback Host/Origin only unless remote access is
    # explicitly enabled, bearer token on every sensitive route, and the
    # browser/developer endpoints stay off outside an explicit dev session.
    @app.middleware("http")
    async def _guard(request, call_next):
        if not host_allowed(request.headers.get("host"), cfg):
            return JSONResponse({"detail": "untrusted Host header"},
                                status_code=400)
        if not origin_allowed(request.headers.get("origin"), cfg):
            return JSONResponse({"detail": "untrusted Origin"},
                                status_code=403)
        path = request.url.path
        if path == "/health" and request.method == "GET":
            return await call_next(request)
        if path in ("/events", "/site-data") and not dev_endpoints_enabled():
            return JSONResponse({"detail": "developer endpoint disabled"},
                                status_code=404)
        token = bearer_token(request.headers.get("authorization"))
        if not token_matches(cfg, token):
            return JSONResponse(
                {"detail": "missing or invalid daemon token"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        return await call_next(request)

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
        index_ready = False
        skills_indexed = 0
        try:
            idx_path = Path(cfg.core.index_path).expanduser()
            if idx_path.exists():
                idx = read_index(idx_path)
                if idx is not None:
                    index_ready = True
                    skills_indexed = len(
                        [s for s in idx.skills if not s.is_fallback])
        except Exception:
            pass
        return {
            "status": "ok",
            "service": "agent-foundry",
            "version": __version__,
            "config_id": config_fingerprint(cfg),
            "index_ready": index_ready,
            "skills_indexed": skills_indexed,
        }

    @app.get("/site-data")
    def site_data():
        """Serve the generated data.json consumed by the reactive store (store.js)."""
        f = _WEB / "data.json"
        if not f.exists():
            raise HTTPException(status_code=404, detail="data.json not generated yet — run scripts/gen-site-data.py")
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

    @app.post("/index", response_model=IndexResponse)
    def do_index():
        skills_dir = Path(cfg.core.skills_dir).expanduser()
        if not skills_dir.exists():
            raise HTTPException(status_code=400, detail=f"skills_dir does not exist: {skills_dir}")

        t0 = time.time()
        idx = build_index(skills_dir)
        out = Path(cfg.core.index_path).expanduser()
        write_index(idx, out)
        invalidate_cache(out)

        # Refresh /health cache lazily
        return IndexResponse(
            total_skills=len(idx.skills),
            took_ms=(time.time() - t0) * 1000.0,
        )

    @app.post("/plan")
    def do_plan(req: PlanRequest):
        idx = get_index_cached(Path(cfg.core.index_path).expanduser(),
                                ttl_seconds=cfg.core.index_cache_ttl_seconds)
        if idx is None:
            raise HTTPException(status_code=409,
                                detail="No index. POST /index first.")
        # Engram fast-path: if we have a high-confidence cached routing for this
        # prompt's N-gram fingerprint, use it directly. Falls through to planner
        # otherwise.
        rerank = cfg.core.default_llm if cfg.planner.rerank_enabled else None
        eg = engram_lookup(db_path, req.prompt, min_confidence=0.6)
        from .planner import plan as planner_run
        try:
            if eg and eg.get("gate_score", 1.0) >= 0.5:
                # Engram annotates the full planner result; it is not a fast path.
                full = planner_run(req, idx, cfg.planner,
                                   weights=get_skill_weights(db_path),
                                   rerank_model=rerank)
                return {**full.model_dump(), "engram_cache_hit": eg}
            return planner_run(req, idx, cfg.planner,
                               weights=get_skill_weights(db_path),
                               rerank_model=rerank)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.get("/engram")
    def do_engram_lookup(prompt: str):
        """Engram-style O(1) instinct lookup for a prompt."""
        hit = engram_lookup(db_path, prompt, min_confidence=0.5)
        return {"hit": hit}

    @app.post("/execute")
    def do_execute(req: ExecuteRequest):
        idx = get_index_cached(Path(cfg.core.index_path).expanduser(),
                                ttl_seconds=cfg.core.index_cache_ttl_seconds)
        if idx is None:
            raise HTTPException(status_code=409,
                                detail="No index. POST /index first.")
        with _Inflight() as depth:
            return executor_run(
                req, model=req.model or cfg.core.default_llm,
                skill_paths=idx.skill_paths,
                db_path=db_path,
                skill_hashes={s.id: s.sha256 for s in idx.skills},
                timeout_seconds=cfg.core.executor_timeout_seconds,
                max_tokens=cfg.core.executor_max_tokens,
                retries=cfg.core.executor_retries,
                policy_mode=cfg.core.policy_mode,
                fallback_models=cfg.core.fallback_llms,
                attest_manifest=Path(cfg.core.skills_dir).expanduser()
                / MANIFEST_NAME,
                attest_key_path=Path(cfg.core.attest_key_path).expanduser(),
                attest_strict=cfg.core.attest_strict,
                options=_executor_options(depth),
            )

    @app.post("/loop")
    def do_loop(req: LoopRequest):
        # Resolve model override if any
        model_override = req.model
        # run_loop uses cfg.core.default_llm unless model_override provided
        with _Inflight() as depth:
            return run_loop(req, cfg=cfg, db_path=db_path,
                            model_override=model_override, queue_depth=depth)

    @app.post("/loop/resume")
    def do_loop_resume(req: LoopResumeRequest):
        return resume_loop(req, cfg=cfg, db_path=db_path, model_override=req.model)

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
