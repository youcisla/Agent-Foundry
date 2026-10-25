"""Execution, observation, policy-decision, attempt, feedback and
aggregate-statistics helpers."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .connections import connect
from .migrations import init_db


def log_execution(
    db_path: Path,
    *,
    skill_id: str,
    prompt: str,
    output: str,
    tokens_used: int,
    duration_seconds: float,
    success: bool,
    error: str | None = None,
    planner_score: float | None = None,
    was_fallback: bool = False,
    judge_corr: float | None = None,
    judge_slop: float | None = None,
    judge_scope: float | None = None,
    judge_verdict: str | None = None,
    cost_usd: float = 0.0,
    model: str | None = None,
    trace_digest: str | None = None,
    phases: dict | None = None,
    repairs: int = 0,
    output_ref: str | None = None,
    judge_status: str | None = None,
    failure_kind: str | None = None,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    cached_tokens: int = 0,
    request_meta: dict | None = None,
    run_config: dict | None = None,
    cost_status: str | None = None,
    calls: list | None = None,
) -> int:
    init_db(db_path)
    conn = connect(db_path, isolation_level=None)
    try:
        cur = conn.execute(
            """INSERT INTO executions
            (timestamp, skill_id, prompt, output, tokens_used, duration_seconds,
             success, error, planner_score, was_fallback,
             judge_corr, judge_slop, judge_scope, judge_verdict, cost_usd,
             model, trace_digest, phases_json, repairs, output_ref, judge_status,
             failure_kind, prompt_tokens, completion_tokens, cached_tokens,
             request_meta_json, run_config_json, cost_status, calls_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                datetime.now(timezone.utc).isoformat(),
                skill_id,
                prompt,
                output,
                int(tokens_used),
                float(duration_seconds),
                1 if success else 0,
                error,
                planner_score,
                1 if was_fallback else 0,
                judge_corr,
                judge_slop,
                judge_scope,
                judge_verdict,
                float(cost_usd),
                model,
                trace_digest,
                json.dumps(phases, sort_keys=True) if phases is not None else None,
                int(repairs),
                output_ref,
                judge_status,
                failure_kind,
                int(prompt_tokens),
                int(completion_tokens),
                int(cached_tokens),
                json.dumps(_jsonable(request_meta), sort_keys=True)
                if request_meta is not None
                else None,
                json.dumps(_jsonable(run_config), sort_keys=True)
                if run_config is not None
                else None,
                cost_status,
                json.dumps(_jsonable(calls), sort_keys=True) if calls is not None else None,
            ),
        )
        return int(cur.lastrowid)
    finally:
        conn.close()


def list_executions(
    db_path: Path, skill_id: str | None = None, limit: int = 20, offset: int = 0
) -> list[dict[str, Any]]:
    """Newest-first execution history without full output bodies."""
    init_db(db_path)
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    sql = """SELECT id, timestamp, skill_id, tokens_used, duration_seconds,
                    success, error, was_fallback, cost_usd, feedback,
                    judge_corr, judge_slop, judge_scope, judge_verdict,
                    model, trace_digest, judge_status, failure_kind, output_ref,
                    repairs, prompt_tokens, completion_tokens, cached_tokens
             FROM executions"""
    params: list[Any] = []
    if skill_id:
        sql += " WHERE skill_id = ?"
        params.append(skill_id)
    sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    conn = connect(db_path)
    try:
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()
    keys = (
        "id",
        "timestamp",
        "skill_id",
        "tokens_used",
        "duration_seconds",
        "success",
        "error",
        "was_fallback",
        "cost_usd",
        "feedback",
        "judge_corr",
        "judge_slop",
        "judge_scope",
        "judge_verdict",
        "model",
        "trace_digest",
        "judge_status",
        "failure_kind",
        "output_ref",
        "repairs",
        "prompt_tokens",
        "completion_tokens",
        "cached_tokens",
    )
    return [dict(zip(keys, row, strict=False)) for row in rows]


def _jsonable(value: Any) -> Any:
    """Convert Pydantic models, dataclasses and containers into JSON-safe values."""
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def log_observation(
    db_path: Path,
    *,
    project_id: str,
    skill_id: str,
    prompt: str,
    outcome: str,
    judge: dict | None = None,
    cost_usd: float = 0.0,
    latency_ms: int = 0,
    plan: list | None = None,
) -> int:
    """Record one execution observation without persisting the full prompt."""
    init_db(db_path)
    prompt_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    judge = judge or {}
    conn = connect(db_path, isolation_level=None)
    try:
        cur = conn.execute(
            """INSERT INTO observations
            (timestamp, project_id, skill_id, prompt_hash, prompt_excerpt,
             plan_json, outcome, judge_corr, judge_slop, judge_scope,
             judge_verdict, cost_usd, latency_ms)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                datetime.now(timezone.utc).isoformat(),
                project_id,
                skill_id,
                prompt_hash,
                prompt[:160],
                json.dumps(_jsonable(plan), ensure_ascii=False) if plan is not None else None,
                outcome,
                judge.get("correctness"),
                judge.get("slop"),
                judge.get("scope"),
                judge.get("verdict"),
                float(cost_usd),
                int(latency_ms),
            ),
        )
        return int(cur.lastrowid)
    finally:
        conn.close()


def log_policy_decision(
    db_path: Path,
    *,
    action_kind: str,
    decision: str,
    rule_id: str | None = None,
    detail: str = "",
    receipt_hash: str = "",
    binding_info: dict | None = None,
) -> int:
    """Record one policy decision for later audit."""
    init_db(db_path)
    conn = connect(db_path, isolation_level=None)
    try:
        cur = conn.execute(
            """INSERT INTO policy_decisions
            (timestamp, action_kind, decision, rule_id, detail, receipt_hash, binding_info)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                datetime.now(timezone.utc).isoformat(),
                action_kind,
                decision,
                rule_id,
                detail,
                receipt_hash,
                json.dumps(binding_info, sort_keys=True) if binding_info is not None else None,
            ),
        )
        return int(cur.lastrowid)
    finally:
        conn.close()


def get_execution(db_path: Path, execution_id: int) -> dict | None:
    """Full execution row, including output_ref and request metadata."""
    init_db(db_path)
    conn = connect(db_path)
    try:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM executions WHERE id = ?", (execution_id,)).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def get_execution_accounting(db_path: Path, execution_id: int) -> dict | None:
    """Cost evidence for one execution, including per-call provenance.

    Rows written before schema v9 have no stored status or call records; they
    report "unknown" instead of being silently treated as free.
    """
    init_db(db_path)
    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT id, cost_usd, cost_status, calls_json FROM executions WHERE id = ?",
            (execution_id,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    try:
        calls = json.loads(row[3]) if row[3] else []
    except (TypeError, ValueError):
        calls = []
    status = row[2] or ("reported" if calls else "unknown")
    return {
        "execution_id": row[0],
        "cost_usd": float(row[1] or 0.0),
        "cost_status": status,
        "calls": calls,
    }


def update_execution_judge(
    db_path: Path,
    execution_id: int,
    *,
    scores: dict | None,
    status: str,
    model: str = "",
) -> bool:
    scores = scores or {}
    init_db(db_path)
    conn = connect(db_path, isolation_level=None)
    try:
        cur = conn.execute(
            """UPDATE executions
               SET judge_corr = ?, judge_slop = ?, judge_scope = ?,
                   judge_verdict = ?, judge_status = ?, model = COALESCE(NULLIF(?, ''), model)
               WHERE id = ?""",
            (
                scores.get("correctness"),
                scores.get("slop"),
                scores.get("scope"),
                scores.get("verdict"),
                status,
                model,
                execution_id,
            ),
        )
        return cur.rowcount > 0
    finally:
        conn.close()


def get_model_success_counts(db_path: Path, skill_id: str | None = None) -> list[dict]:
    init_db(db_path)
    sql = """SELECT skill_id, COALESCE(model, ''), SUM(success), COUNT(*)
             FROM executions
             WHERE model IS NOT NULL"""
    params: list[Any] = []
    if skill_id:
        sql += " AND skill_id = ?"
        params.append(skill_id)
    sql += " GROUP BY skill_id, model"
    conn = connect(db_path)
    try:
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()
    return [
        {
            "skill_id": r[0],
            "model": r[1],
            "successes": int(r[2] or 0),
            "failures": int(r[3] or 0) - int(r[2] or 0),
        }
        for r in rows
    ]


def start_attempt(
    db_path: Path,
    *,
    skill_id: str,
    model: str,
    dedupe_hash: str,
    session_id: int | None = None,
    parent_id: int | None = None,
    round_idx: int = 0,
) -> int:
    init_db(db_path)
    now = datetime.now(timezone.utc).isoformat()
    conn = connect(db_path, isolation_level=None)
    try:
        cur = conn.execute(
            """INSERT INTO attempts
               (session_id, skill_id, model, dedupe_hash, parent_id, round_idx,
                status, created, updated)
               VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
            (session_id, skill_id, model, dedupe_hash, parent_id, round_idx, now, now),
        )
        return int(cur.lastrowid)
    finally:
        conn.close()


def finish_attempt(db_path: Path, attempt_id: int, status: str) -> bool:
    if status not in ("ok", "failed", "skipped"):
        raise ValueError("status must be ok, failed, or skipped")
    init_db(db_path)
    conn = connect(db_path, isolation_level=None)
    try:
        cur = conn.execute(
            "UPDATE attempts SET status = ?, updated = ? WHERE id = ?",
            (status, datetime.now(timezone.utc).isoformat(), attempt_id),
        )
        return cur.rowcount > 0
    finally:
        conn.close()


def set_feedback(db_path: Path, execution_id: int, feedback: int) -> bool:
    """feedback: 1 = thumbs_up, -1 = thumbs_down."""
    if feedback not in (1, -1):
        return False
    init_db(db_path)
    conn = connect(db_path, isolation_level=None)
    try:
        cur = conn.execute(
            "UPDATE executions SET feedback = ? WHERE id = ?", (feedback, execution_id)
        )
        return cur.rowcount > 0
    finally:
        conn.close()


def count_executions(db_path: Path) -> int:
    if not db_path.exists():
        return 0
    with closing(connect(db_path)) as conn:
        cur = conn.execute("SELECT COUNT(*) FROM executions")
        return int(cur.fetchone()[0])


def get_stats(db_path: Path) -> dict:
    init_db(db_path)
    stats = {
        "total_executions": 0,
        "successful": 0,
        "failed": 0,
        "fallback_count": 0,
        "avg_tokens": 0,
        "avg_duration": 0,
        "thumbs_up": 0,
        "thumbs_down": 0,
        "instincts_count": 0,
    }
    try:
        with closing(connect(db_path)) as conn:
            row = conn.execute("SELECT COUNT(*) FROM executions").fetchone()
            stats["total_executions"] = row[0] if row else 0
            row = conn.execute("SELECT COUNT(*) FROM executions WHERE success = 1").fetchone()
            stats["successful"] = row[0] if row else 0
            stats["failed"] = stats["total_executions"] - stats["successful"]
            row = conn.execute("SELECT COUNT(*) FROM executions WHERE was_fallback = 1").fetchone()
            stats["fallback_count"] = row[0] if row else 0
            row = conn.execute(
                "SELECT AVG(tokens_used) FROM executions WHERE success = 1"
            ).fetchone()
            stats["avg_tokens"] = round(row[0]) if row and row[0] else 0
            row = conn.execute(
                "SELECT AVG(duration_seconds) FROM executions WHERE success = 1"
            ).fetchone()
            stats["avg_duration"] = round(row[0], 2) if row and row[0] else 0
            row = conn.execute("SELECT COUNT(*) FROM executions WHERE feedback = 1").fetchone()
            stats["thumbs_up"] = row[0] if row else 0
            row = conn.execute("SELECT COUNT(*) FROM executions WHERE feedback = -1").fetchone()
            stats["thumbs_down"] = row[0] if row else 0
            row = conn.execute("SELECT COUNT(*) FROM instincts").fetchone()
            stats["instincts_count"] = row[0] if row else 0
    except Exception:
        pass
    return stats
