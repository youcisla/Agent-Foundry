"""Loop: plan -> budget guard -> execute -> return."""

from __future__ import annotations

import time
import uuid
from pathlib import Path

from .config import Config
from .executor import (
    accounting_for,
    call_budget_error,
    check_attestation,
    complete_chain,
    dispatch,
    estimate_prompt_tokens,
    full_output_available,
    policy_block,
    prepare_messages,
    record_observation,
    sanitize_error,
)
from .indexer import GENERIC_REASONING_ID, get_index_cached
from .invocation import build_invocation, request_digest
from .judge import JudgeResult, judge_output
from .models import (
    CallRecord,
    LoopRequest,
    LoopResponse,
    LoopResumeRequest,
    PlanResult,
    TokenEstimate,
)
from .planner import rank_skills
from .replay import request_metadata, trace_digest
from .timing import PhaseTimer


def _estimate_total(
    req,
    idx,
    chosen_skill_id: str,
    cfg: Config | None = None,
    db_path=None,
    queue_depth: int = 0,
) -> TokenEstimate:
    """Estimate total tokens. Measured completion tokens win when enabled."""
    skill = next((s for s in idx.skills if s.id == chosen_skill_id), None)
    in_tok = int(skill.estimated_token_cost.get("input", 0)) if skill else 500
    out_tok = int(skill.estimated_token_cost.get("output", 0)) if skill else 1500
    in_tok += estimate_prompt_tokens(req.prompt)
    if cfg is not None and cfg.core.perf_cache_enabled and db_path is not None:
        try:
            from .perf_cache import estimate as perf_estimate

            measured = perf_estimate(
                db_path,
                model=cfg.core.default_llm,
                skill_id=chosen_skill_id,
                queue_depth=queue_depth,
                ttl_seconds=cfg.core.perf_cache_ttl_seconds,
                enabled=True,
            )
            if measured and measured.get("avg_completion_tokens"):
                out_tok = max(1, round(measured["avg_completion_tokens"]))
        except Exception:
            pass
    return TokenEstimate(input=in_tok, output=out_tok)


def _pick_skill(
    prompt: str, idx, cfg: Config, weights: dict[str, float] | None = None
) -> tuple[str | None, list[PlanResult], float | None]:
    """Pick the best skill. Return (skill_id, plan, planner_score).
    If nothing matches, use the generic-reasoning fallback."""
    rerank = cfg.core.default_llm if cfg.planner.rerank_enabled else None
    ranked = rank_skills(prompt, idx, cfg.planner, weights=weights, rerank_model=rerank)
    if ranked:
        top = ranked[0]
        return (top.skill_id, ranked, top.score)
    return (GENERIC_REASONING_ID, [], None)


def _compact_history(history: list, max_tokens: int, keep_turns: int) -> tuple[list, int, int]:
    """Drop oldest turns until the estimate fits. Newest `keep_turns` stay."""
    if max_tokens <= 0 or not history:
        return list(history), 0, 0

    def tokens(items: list) -> int:
        return sum(
            estimate_prompt_tokens(str(t.get("user", "")))
            + estimate_prompt_tokens(str(t.get("assistant", "")))
            for t in items
        )

    compacted = list(history)
    dropped_turns = 0
    dropped_tokens = 0
    while len(compacted) > max(0, keep_turns) and tokens(compacted) > max_tokens:
        removed = compacted.pop(0)
        dropped_turns += 1
        dropped_tokens += estimate_prompt_tokens(
            str(removed.get("user", ""))
        ) + estimate_prompt_tokens(str(removed.get("assistant", "")))
    return compacted, dropped_turns, dropped_tokens


def _judge_quality(judged: JudgeResult | None) -> float | None:
    """Normalized quality q/10 from a validated judge result."""
    if judged is None or not judged.ok or not judged.scores:
        return None
    value = judged.scores.get("quality")
    return float(value) if isinstance(value, (int, float)) else None


def _log_loop(
    db_path,
    *,
    req,
    skill_id,
    text,
    tokens_used,
    dur,
    success,
    error,
    planner_score,
    was_fallback,
    cfg,
    judged: JudgeResult | None,
    digest,
    phases,
    attempts,
    repairs,
    output_ref,
    failure_kind,
    usage,
    meta,
    config,
    cost_usd: float = 0.0,
    cost_status: str = "unknown",
    model: str = "",
    calls: list | None = None,
    persist_content: bool = True,
) -> int | None:
    if db_path is None:
        return None
    from .logging_db import log_execution

    scores = judged.scores if judged and judged.ok else {}
    prompt_tokens = int((usage or {}).get("prompt_tokens") or 0)
    completion_tokens = int((usage or {}).get("completion_tokens") or 0)
    cached = 0
    details = (usage or {}).get("prompt_tokens_details") or {}
    if isinstance(details, dict):
        cached = int(details.get("cached_tokens") or 0)
    execution_id = log_execution(
        db_path,
        skill_id=skill_id,
        prompt=req.prompt if persist_content else "",
        output=text if persist_content else "",
        tokens_used=tokens_used,
        duration_seconds=dur,
        success=success,
        error=error,
        planner_score=planner_score,
        was_fallback=was_fallback,
        judge_corr=scores.get("correctness") if scores else None,
        judge_slop=scores.get("slop") if scores else None,
        judge_scope=scores.get("scope") if scores else None,
        judge_verdict=scores.get("verdict") if scores else None,
        cost_usd=cost_usd,
        cost_status=cost_status,
        model=model,
        calls=calls,
        trace_digest=digest,
        phases=phases,
        repairs=repairs,
        output_ref=output_ref,
        judge_status=judged.status if judged else None,
        failure_kind=failure_kind,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_tokens=cached,
        request_meta=meta,
        run_config=config,
    )
    request_id = getattr(req, "request_id", None)
    if execution_id is not None and request_id:
        from .logging_db import complete_request

        complete_request(
            db_path,
            request_id=request_id,
            project_id=getattr(req, "project_id", None) or "",
            state="completed",
            execution_id=execution_id,
            error=error,
        )
    return execution_id


def _replay_loop_response(db_path, claim: dict, *, preview_chars: int) -> LoopResponse:
    """Return the recorded outcome of an already-known loop request id."""
    state = claim.get("state")
    if state == "conflict":
        return LoopResponse(
            success=False,
            error=claim.get("error"),
            failure_kind="request_conflict",
        )
    execution_id = claim.get("execution_id")
    row = None
    if execution_id is not None:
        from .logging_db import get_execution

        row = get_execution(db_path, int(execution_id))
    if row is None:
        return LoopResponse(
            success=False,
            error=claim.get("error")
            or "request completed earlier but its execution record is not retained",
            failure_kind="request_incomplete",
        )
    output = row.get("output") or ""
    success = bool(row.get("success"))
    if success and not output:
        return LoopResponse(
            success=False,
            error=(
                "request completed earlier but its content was not retained; "
                "use a new request_id to run it again"
            ),
            failure_kind="request_incomplete",
        )
    return LoopResponse(
        skill_id=row.get("skill_id"),
        output=output[:preview_chars],
        tokens_used=int(row.get("tokens_used") or 0),
        duration_seconds=float(row.get("duration_seconds") or 0.0),
        success=success,
        error=row.get("error"),
        was_fallback=bool(row.get("was_fallback")),
        cost_usd=float(row.get("cost_usd") or 0.0),
        model=row.get("model") or "",
        trace_digest=row.get("trace_digest") or "",
        output_ref=row.get("output_ref"),
        cost_status=row.get("cost_status") or "unknown",
        full_output_available=bool(row.get("output_ref")) or len(output) <= preview_chars,
        failure_kind=row.get("failure_kind"),
    )


def run_loop(
    req: LoopRequest,
    *,
    cfg: Config,
    db_path,
    model_override: str | None = None,
    queue_depth: int = 0,
    options: dict | None = None,
) -> LoopResponse:
    timer = PhaseTimer()
    t0 = time.time()
    policy = build_invocation(
        cfg, req, model=model_override, queue_depth=queue_depth, options=options
    )
    persist_content = policy.persist_content

    with timer.phase("index"):
        idx = get_index_cached(
            Path(cfg.core.index_path).expanduser(),
            ttl_seconds=cfg.core.index_cache_ttl_seconds,
        )
    if idx is None:
        return LoopResponse(
            success=False,
            error="No skill index. Run `agent-foundry init && agent-foundry index`.",
            was_fallback=False,
            phases=timer.phases,
            failure_kind="internal",
        )

    attest_err = check_attestation(policy)
    if attest_err:
        return LoopResponse(
            success=False,
            error=attest_err,
            was_fallback=False,
            phases=timer.phases,
            failure_kind="attest",
        )

    inbound = policy_block(policy, req.prompt, "inbound", db_path)
    if inbound is not None:
        return LoopResponse(
            success=False,
            error=f"policy {inbound.decision}: {inbound.rule_id}",
            requires_confirmation=inbound.decision == "confirm",
            was_fallback=False,
            phases=timer.phases,
            failure_kind="policy",
        )

    from .logging_db import get_skill_weights

    with timer.phase("plan"):
        skill_id, plan_list, planner_score = _pick_skill(
            req.prompt, idx, cfg, weights=get_skill_weights(db_path)
        )
    if skill_id is None:
        return LoopResponse(
            plan=plan_list,
            success=False,
            error="No skill could be selected.",
            was_fallback=False,
            phases=timer.phases,
            failure_kind="internal",
        )

    was_fallback = skill_id == GENERIC_REASONING_ID
    if was_fallback:
        skill = next(s for s in idx.skills if s.id == skill_id)
        plan_list = [
            PlanResult(
                skill_id=skill_id,
                name=skill.name,
                description=skill.description,
                score=0.0,
                matched_patterns=[],
                estimated_cost=TokenEstimate(
                    input=int(skill.estimated_token_cost.get("input", 0)),
                    output=int(skill.estimated_token_cost.get("output", 0)),
                ),
                location=skill.location,
            )
        ]

    with timer.phase("budget"):
        estimate = _estimate_total(req, idx, skill_id, cfg, db_path, queue_depth)
        budget = req.budget if req.budget is not None else cfg.core.token_budget
        over = estimate.total > budget or (
            policy.per_call_token_budget > 0 and estimate.total > policy.per_call_token_budget
        )
    if over and not req.force:
        return LoopResponse(
            plan=plan_list,
            skill_id=skill_id,
            requires_confirmation=True,
            estimated_cost=estimate,
            was_fallback=was_fallback,
            phases=timer.phases,
            failure_kind="budget",
        )

    request_claim: dict | None = None
    request_key = policy.request_id or ""
    request_project = getattr(req, "project_id", None) or ""
    if request_key and db_path is not None:
        from .logging_db import claim_request

        request_claim = claim_request(
            db_path,
            request_id=request_key,
            project_id=request_project,
            payload_digest=request_digest(req, policy),
        )
        if request_claim["state"] != "claimed":
            return _replay_loop_response(
                db_path, request_claim, preview_chars=policy.output_preview_chars
            )

    def fail_request(error: str) -> None:
        if request_claim is None or db_path is None:
            return
        from .logging_db import complete_request

        complete_request(
            db_path,
            request_id=request_key,
            project_id=request_project,
            state="failed",
            error=error,
        )

    from .logging_db import (
        claim_loop_session,
        commit_loop_turn,
        create_loop_session,
    )

    model = policy.primary_model
    messages_chain = list(policy.model_chain)
    fallback_prompt = policy.fallback_prompt
    skill_hash = next((s.sha256 for s in idx.skills if s.id == skill_id), "")
    session_id = create_loop_session(db_path, req.prompt, skill_id, history=[])
    policy = policy.with_session(session_id)
    claim_id = uuid.uuid4().hex
    if not claim_loop_session(db_path, session_id, 0, claim_id):
        fail_request("could not claim the new session")
        return LoopResponse(
            success=False,
            error="could not claim the new session",
            was_fallback=was_fallback,
            session_id=session_id,
            phases=timer.phases,
            failure_kind="internal",
        )
    attempt_id = None
    if db_path is not None:
        import hashlib

        from .logging_db import start_attempt

        attempt_id = start_attempt(
            db_path,
            skill_id=skill_id,
            model=messages_chain[0],
            dedupe_hash=hashlib.sha256(
                f"{skill_id}|{req.prompt}|{messages_chain[0]}".encode()
            ).hexdigest(),
            session_id=session_id,
        )

    history: list = []
    text = ""
    tokens_used = 0
    cost_usd = 0.0
    cost_status = "unknown"
    call_log: list[CallRecord] = []
    usage: dict = {}
    attempts = 1
    used_model = messages_chain[0]
    repairs = 0
    output_ref = None
    judged: JudgeResult | None = None
    digest = ""
    meta: dict | None = None
    config: dict | None = None

    try:
        with timer.phase("execute"):
            messages, _ = prepare_messages(
                skill_id,
                req.prompt,
                idx.skill_paths,
                policy,
                expected_sha256=skill_hash,
                history=history,
            )
            err = call_budget_error(messages, policy)
            if err is not None:
                dur = time.time() - t0
                commit_loop_turn(db_path, session_id, claim_id, status="failed", output="")
                if attempt_id is not None:
                    from .logging_db import finish_attempt

                    finish_attempt(db_path, attempt_id, "failed")
                _log_loop(
                    db_path,
                    req=req,
                    skill_id=skill_id,
                    text="",
                    tokens_used=0,
                    dur=dur,
                    success=False,
                    error=err,
                    planner_score=planner_score,
                    was_fallback=was_fallback,
                    cfg=cfg,
                    judged=None,
                    digest="",
                    phases=timer.phases,
                    attempts=attempts,
                    repairs=0,
                    output_ref=None,
                    failure_kind="budget",
                    usage={},
                    meta=None,
                    config=None,
                    persist_content=persist_content,
                )
                record_observation(
                    db_path,
                    policy.project_id,
                    skill_id,
                    req.prompt if persist_content else "",
                    "error",
                    latency_ms=int(dur * 1000),
                    plan=plan_list,
                )
                fail_request(err)
                return LoopResponse(
                    plan=plan_list,
                    skill_id=skill_id,
                    success=False,
                    error=err,
                    duration_seconds=dur,
                    was_fallback=was_fallback,
                    session_id=session_id,
                    phases=timer.phases,
                    failure_kind="budget",
                )
            dispatched = dispatch(
                messages,
                policy,
                calls=call_log,
                db_path=db_path,
                skill_id=skill_id,
                chain_runner=complete_chain,
                role="primary",
                seed=req.seed,
                temperature=req.temperature,
            )
            text, tokens_used, cost_usd, used_model, attempts, usage = dispatched
            cost_usd, cost_status = accounting_for(call_log, cost_usd, usage)
    except Exception as exc:
        dur = time.time() - t0
        safe_error = sanitize_error(str(exc), policy.policy_mode)
        commit_loop_turn(db_path, session_id, claim_id, status="failed", output="")
        if attempt_id is not None:
            from .logging_db import finish_attempt

            finish_attempt(db_path, attempt_id, "failed")
        _log_loop(
            db_path,
            req=req,
            skill_id=skill_id,
            text="",
            tokens_used=0,
            dur=dur,
            success=False,
            error=safe_error[: policy.error_max_chars],
            planner_score=planner_score,
            was_fallback=was_fallback,
            cfg=cfg,
            judged=None,
            digest="",
            phases=timer.phases,
            attempts=attempts,
            repairs=0,
            output_ref=None,
            failure_kind="provider",
            usage={},
            meta=None,
            config=None,
            cost_usd=cost_usd,
            cost_status=cost_status,
            model=used_model,
            calls=call_log,
            persist_content=persist_content,
        )
        record_observation(
            db_path,
            policy.project_id,
            skill_id,
            req.prompt if persist_content else "",
            "error",
            latency_ms=int(dur * 1000),
            plan=plan_list,
        )
        return LoopResponse(
            plan=plan_list,
            skill_id=skill_id,
            success=False,
            error=safe_error[: policy.error_max_chars],
            duration_seconds=dur,
            was_fallback=was_fallback,
            session_id=session_id,
            phases=timer.phases,
            failure_kind="provider",
            model=used_model,
            cost_status=cost_status,
        )

    dur = time.time() - t0
    outbound = policy_block(policy, text, "outbound", db_path)
    if outbound is not None:
        err = f"policy {outbound.decision}: {outbound.rule_id}"
        commit_loop_turn(db_path, session_id, claim_id, status="failed", output="")
        if attempt_id is not None:
            from .logging_db import finish_attempt

            finish_attempt(db_path, attempt_id, "failed")
        _log_loop(
            db_path,
            req=req,
            skill_id=skill_id,
            text="",
            tokens_used=tokens_used,
            dur=dur,
            success=False,
            error=err,
            planner_score=planner_score,
            was_fallback=was_fallback,
            cfg=cfg,
            judged=None,
            digest="",
            phases=timer.phases,
            attempts=attempts,
            repairs=0,
            output_ref=None,
            failure_kind="policy",
            usage=usage,
            meta=None,
            config=None,
            cost_usd=cost_usd,
            cost_status=cost_status,
            model=used_model,
            calls=call_log,
            persist_content=persist_content,
        )
        record_observation(
            db_path,
            policy.project_id,
            skill_id,
            req.prompt if persist_content else "",
            "error",
            cost_usd=cost_usd,
            latency_ms=int(dur * 1000),
            plan=plan_list,
        )
        return LoopResponse(
            plan=plan_list,
            skill_id=skill_id,
            success=False,
            error=err,
            tokens_used=tokens_used,
            duration_seconds=dur,
            was_fallback=was_fallback,
            cost_usd=cost_usd,
            model=used_model,
            session_id=session_id,
            phases=timer.phases,
            cost_status=cost_status,
            full_output_available=False,
            failure_kind="policy",
        )

    digest = trace_digest(
        skill_id=skill_id,
        skill_sha256=skill_hash,
        models=messages_chain,
        messages=messages,
        output=text,
        schema=None,
        seed=req.seed,
        temperature=req.temperature,
    )
    meta = request_metadata(
        skill_id=skill_id,
        skill_sha256=skill_hash,
        models=messages_chain,
        messages=messages,
        seed=req.seed,
        temperature=req.temperature,
    )
    from .replay import run_config

    config = run_config(
        skill_id=skill_id,
        models=messages_chain,
        seed=req.seed,
        temperature=req.temperature,
        schema=None,
    )

    # Content opt-out: no spill file, session output, or history is written.
    if persist_content and policy.spill_enabled:
        try:
            from .spill import default_spill_root, save_output

            output_ref = save_output(
                Path(policy.spill_root) if policy.spill_root else default_spill_root(),
                session_id=session_id,
                execution_id=uuid.uuid4().hex,
                text=text,
            )
        except Exception:
            output_ref = None

    truncated = text[: policy.output_preview_chars]
    commit_loop_turn(
        db_path,
        session_id,
        claim_id,
        status="completed",
        output=text if persist_content else "",
        increment_turn=True,
        history=([*history, {"user": req.prompt, "assistant": text}] if persist_content else []),
    )
    if attempt_id is not None:
        from .logging_db import finish_attempt

        finish_attempt(db_path, attempt_id, "ok")

    if getattr(req, "judge", False):
        with timer.phase("judge"):
            judged = judge_output(
                task=req.prompt,
                output=truncated,
                model=model,
                skill_paths=idx.skill_paths,
                fallback_prompt=fallback_prompt,
                timeout_seconds=cfg.core.judge_timeout_seconds,
                retries=cfg.core.judge_retries,
            )
            call_log.append(
                CallRecord(
                    role="judge",
                    requested_model=model,
                    model=judged.model or model,
                    duration_seconds=judged.duration_s,
                    status="ok" if judged.ok else judged.status,
                    attempt_index=max(1, judged.attempts),
                    cost_status="unknown",
                )
            )
            quality = _judge_quality(judged)
            escalation = getattr(cfg.core, "judge_escalation_model", "")
            if (
                judged.ok
                and escalation
                and quality is not None
                and quality < cfg.core.judge_escalation_threshold
            ):
                judged = judge_output(
                    task=req.prompt,
                    output=truncated,
                    model=escalation,
                    skill_paths=idx.skill_paths,
                    fallback_prompt=fallback_prompt,
                    timeout_seconds=cfg.core.judge_timeout_seconds,
                    retries=cfg.core.judge_retries,
                )
                call_log.append(
                    CallRecord(
                        role="judge",
                        requested_model=escalation,
                        model=judged.model or escalation,
                        duration_seconds=judged.duration_s,
                        status="ok" if judged.ok else judged.status,
                        attempt_index=max(1, judged.attempts),
                        cost_status="unknown",
                    )
                )
        cost_usd, cost_status = accounting_for(call_log, cost_usd, usage)

    judged_payload = judged.scores if judged and judged.ok else None
    with timer.phase("persist"):
        _log_loop(
            db_path,
            req=req,
            skill_id=skill_id,
            text=truncated,
            tokens_used=tokens_used,
            dur=dur,
            success=True,
            error=None,
            planner_score=planner_score,
            was_fallback=was_fallback,
            cfg=cfg,
            judged=judged,
            digest=digest,
            phases=timer.phases,
            attempts=attempts,
            repairs=repairs,
            output_ref=output_ref,
            failure_kind=None,
            usage=usage,
            meta=meta,
            config=config,
            cost_usd=cost_usd,
            cost_status=cost_status,
            model=used_model,
            calls=call_log,
            persist_content=persist_content,
        )
        record_observation(
            db_path,
            policy.project_id,
            skill_id,
            req.prompt if persist_content else "",
            "success",
            judge=judged_payload,
            cost_usd=cost_usd,
            latency_ms=int(dur * 1000),
            plan=plan_list,
        )
        if policy.perf_cache_enabled and db_path is not None:
            try:
                from .perf_cache import record_sample

                record_sample(
                    db_path,
                    model=used_model,
                    skill_id=skill_id,
                    queue_depth=queue_depth,
                    duration_ms=int(dur * 1000),
                    success=True,
                    prompt_tokens=int(usage.get("prompt_tokens") or 0),
                    completion_tokens=int(usage.get("completion_tokens") or 0),
                    cost_usd=cost_usd,
                    enabled=True,
                )
            except Exception:
                pass

    return LoopResponse(
        plan=plan_list,
        skill_id=skill_id,
        output=truncated,
        tokens_used=tokens_used,
        duration_seconds=dur,
        success=True,
        was_fallback=was_fallback,
        judge_score=judged_payload,
        judged=bool(judged and judged.ok),
        judge_status=judged.status if judged else None,
        cost_usd=cost_usd,
        model=used_model,
        session_id=session_id,
        trace_digest=digest,
        phases=timer.phases,
        attempts=attempts,
        repairs=repairs,
        output_ref=output_ref,
        cost_status=cost_status,
        full_output_available=full_output_available(text, policy.output_preview_chars, output_ref),
    )


def resume_loop(
    req: LoopResumeRequest,
    *,
    cfg: Config,
    db_path,
    model_override: str | None = None,
    options: dict | None = None,
) -> LoopResponse:
    """Continue an existing loop session with a follow-up prompt."""
    from .logging_db import (
        claim_loop_session,
        commit_loop_turn,
        get_loop_session,
        release_loop_claim,
    )

    timer = PhaseTimer()
    policy = build_invocation(
        cfg, req, model=model_override, session_id=req.session_id, options=options
    )
    persist_content = policy.persist_content
    session = get_loop_session(db_path, req.session_id)
    if session is None:
        return LoopResponse(
            success=False,
            error=f"loop session {req.session_id} not found",
            phases=timer.phases,
            failure_kind="internal",
        )

    idx = get_index_cached(
        Path(cfg.core.index_path).expanduser(),
        ttl_seconds=cfg.core.index_cache_ttl_seconds,
    )
    if idx is None:
        return LoopResponse(
            success=False,
            error="No skill index. Run `agent-foundry init && agent-foundry index`.",
            phases=timer.phases,
            failure_kind="internal",
        )

    attest_err = check_attestation(policy)
    if attest_err:
        return LoopResponse(
            success=False, error=attest_err, phases=timer.phases, failure_kind="attest"
        )
    inbound = policy_block(policy, req.prompt, "inbound", db_path)
    if inbound is not None:
        return LoopResponse(
            success=False,
            error=f"policy {inbound.decision}: {inbound.rule_id}",
            requires_confirmation=inbound.decision == "confirm",
            session_id=req.session_id,
            phases=timer.phases,
            failure_kind="policy",
        )

    skill_id = session["skill_id"]
    if skill_id != GENERIC_REASONING_ID and skill_id not in idx.skill_paths:
        return LoopResponse(
            success=False,
            error=(
                f"unknown skill id {skill_id!r} in session {req.session_id}; "
                "re-index or start a new session"
            ),
            session_id=req.session_id,
            phases=timer.phases,
            failure_kind="unknown_skill",
        )
    skill_hash = next((s.sha256 for s in idx.skills if s.id == skill_id), "")
    messages_chain = list(policy.model_chain)
    was_fallback = skill_id == GENERIC_REASONING_ID

    history = session.get("history") or []
    if not history and session.get("output"):
        history = [{"user": session.get("prompt", ""), "assistant": session["output"]}]
    history, compacted_turns, _dropped_tokens = _compact_history(
        history,
        cfg.core.max_history_tokens,
        cfg.core.history_keep_turns,
    )

    request_claim: dict | None = None
    request_key = policy.request_id or ""
    request_project = getattr(req, "project_id", None) or ""
    if request_key and db_path is not None:
        from .logging_db import claim_request

        request_claim = claim_request(
            db_path,
            request_id=request_key,
            project_id=request_project,
            payload_digest=request_digest(req, policy),
        )
        if request_claim["state"] != "claimed":
            return _replay_loop_response(
                db_path, request_claim, preview_chars=policy.output_preview_chars
            )

    def fail_request(error: str) -> None:
        if request_claim is None or db_path is None:
            return
        from .logging_db import complete_request

        complete_request(
            db_path,
            request_id=request_key,
            project_id=request_project,
            state="failed",
            error=error,
        )

    claim_id = uuid.uuid4().hex
    expected_revision = (
        req.expected_revision
        if getattr(req, "expected_revision", None) is not None
        else session.get("revision", 0)
    )
    if not claim_loop_session(db_path, req.session_id, expected_revision, claim_id):
        fail_request("session conflict before dispatch")
        return LoopResponse(
            success=False,
            error=(
                "session conflict: another turn is in progress or the "
                f"revision moved past {expected_revision}; reload and retry"
            ),
            session_id=req.session_id,
            phases=timer.phases,
            failure_kind="session_conflict",
        )

    call_log: list[CallRecord] = []
    used_model = messages_chain[0]
    cost_usd = 0.0
    cost_status = "unknown"
    t0 = time.time()
    try:
        with timer.phase("execute"):
            messages, _ = prepare_messages(
                skill_id,
                req.prompt,
                idx.skill_paths,
                policy,
                expected_sha256=skill_hash,
                history=history,
            )
            budget_err = call_budget_error(messages, policy)
            if budget_err is not None:
                release_loop_claim(db_path, req.session_id, claim_id)
                fail_request(budget_err)
                return LoopResponse(
                    skill_id=skill_id,
                    success=False,
                    error=budget_err,
                    duration_seconds=time.time() - t0,
                    was_fallback=was_fallback,
                    session_id=req.session_id,
                    phases=timer.phases,
                    failure_kind="budget",
                )
            dispatched = dispatch(
                messages,
                policy,
                calls=call_log,
                db_path=db_path,
                skill_id=skill_id,
                chain_runner=complete_chain,
                role="primary",
                seed=req.seed,
                temperature=req.temperature,
            )
            text, tokens_used, cost_usd, used_model, attempts, usage = dispatched
            cost_usd, cost_status = accounting_for(call_log, cost_usd, usage)
    except Exception as exc:
        dur = time.time() - t0
        safe_error = sanitize_error(str(exc), policy.policy_mode)
        commit_loop_turn(db_path, req.session_id, claim_id, status="failed", output="")
        _log_loop(
            db_path,
            req=req,
            skill_id=skill_id,
            text="",
            tokens_used=0,
            dur=dur,
            success=False,
            error=safe_error[: policy.error_max_chars],
            planner_score=None,
            was_fallback=was_fallback,
            cfg=cfg,
            judged=None,
            digest="",
            phases=timer.phases,
            attempts=1,
            repairs=0,
            output_ref=None,
            failure_kind="provider",
            usage={},
            meta=None,
            config=None,
            cost_usd=cost_usd,
            cost_status=cost_status,
            model=used_model,
            calls=call_log,
            persist_content=persist_content,
        )
        record_observation(
            db_path,
            policy.project_id,
            skill_id,
            req.prompt if persist_content else "",
            "error",
            latency_ms=int(dur * 1000),
        )
        return LoopResponse(
            skill_id=skill_id,
            success=False,
            error=safe_error[: policy.error_max_chars],
            duration_seconds=dur,
            was_fallback=was_fallback,
            model=used_model,
            session_id=req.session_id,
            phases=timer.phases,
            cost_status=cost_status,
            failure_kind="provider",
        )

    dur = time.time() - t0
    truncated = text[: policy.output_preview_chars]
    outbound = policy_block(policy, text, "outbound", db_path)
    if outbound is not None:
        err = f"policy {outbound.decision}: {outbound.rule_id}"
        commit_loop_turn(db_path, req.session_id, claim_id, status="failed", output="")
        _log_loop(
            db_path,
            req=req,
            skill_id=skill_id,
            text="",
            tokens_used=tokens_used,
            dur=dur,
            success=False,
            error=err,
            planner_score=None,
            was_fallback=was_fallback,
            cfg=cfg,
            judged=None,
            digest="",
            phases=timer.phases,
            attempts=attempts,
            repairs=0,
            output_ref=None,
            failure_kind="policy",
            usage=usage,
            meta=None,
            config=None,
            cost_usd=cost_usd,
            cost_status=cost_status,
            model=used_model,
            calls=call_log,
            persist_content=persist_content,
        )
        record_observation(
            db_path,
            policy.project_id,
            skill_id,
            req.prompt if persist_content else "",
            "error",
            cost_usd=cost_usd,
            latency_ms=int(dur * 1000),
        )
        return LoopResponse(
            skill_id=skill_id,
            success=False,
            error=err,
            tokens_used=tokens_used,
            duration_seconds=dur,
            was_fallback=was_fallback,
            cost_usd=cost_usd,
            model=used_model,
            session_id=req.session_id,
            phases=timer.phases,
            cost_status=cost_status,
            full_output_available=False,
            failure_kind="policy",
        )

    digest = trace_digest(
        skill_id=skill_id,
        skill_sha256=skill_hash,
        models=messages_chain,
        messages=messages,
        output=text,
        schema=None,
        seed=req.seed,
        temperature=req.temperature,
    )
    meta = request_metadata(
        skill_id=skill_id,
        skill_sha256=skill_hash,
        models=messages_chain,
        messages=messages,
        seed=req.seed,
        temperature=req.temperature,
    )
    from .replay import run_config

    config = run_config(
        skill_id=skill_id,
        models=messages_chain,
        seed=req.seed,
        temperature=req.temperature,
        schema=None,
    )

    output_ref = None
    if persist_content and policy.spill_enabled:
        try:
            from .spill import default_spill_root, save_output

            output_ref = save_output(
                Path(policy.spill_root) if policy.spill_root else default_spill_root(),
                session_id=req.session_id,
                execution_id=uuid.uuid4().hex,
                text=text,
            )
        except Exception:
            output_ref = None

    with timer.phase("persist"):
        commit_loop_turn(
            db_path,
            req.session_id,
            claim_id,
            status="completed",
            output=text if persist_content else "",
            increment_turn=True,
            history=(
                [*history, {"user": req.prompt, "assistant": text}] if persist_content else []
            ),
        )
        _log_loop(
            db_path,
            req=req,
            skill_id=skill_id,
            text=truncated,
            tokens_used=tokens_used,
            dur=dur,
            success=True,
            error=None,
            planner_score=None,
            was_fallback=was_fallback,
            cfg=cfg,
            judged=None,
            digest=digest,
            phases=timer.phases,
            attempts=attempts,
            repairs=0,
            output_ref=output_ref,
            failure_kind=None,
            usage=usage,
            meta=meta,
            config=config,
            cost_usd=cost_usd,
            cost_status=cost_status,
            model=used_model,
            calls=call_log,
            persist_content=persist_content,
        )
        record_observation(
            db_path,
            policy.project_id,
            skill_id,
            req.prompt if persist_content else "",
            "success",
            cost_usd=cost_usd,
            latency_ms=int(dur * 1000),
        )
    return LoopResponse(
        skill_id=skill_id,
        output=truncated,
        tokens_used=tokens_used,
        duration_seconds=dur,
        success=True,
        was_fallback=was_fallback,
        cost_usd=cost_usd,
        model=used_model,
        session_id=req.session_id,
        trace_digest=digest,
        phases=timer.phases,
        attempts=attempts,
        output_ref=output_ref,
        cost_status=cost_status,
        full_output_available=full_output_available(text, policy.output_preview_chars, output_ref),
        compacted_turns=compacted_turns,
    )
