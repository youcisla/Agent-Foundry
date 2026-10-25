"""Skill weights and the learn / learn_scoped aggregation passes."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .connections import connect
from .engram import ngram_hashes
from .identity import current_project_id
from .migrations import init_db


def get_skill_weights(db_path: Path) -> dict[str, float]:
    """Learned per-skill multipliers from judge scores and feedback."""
    if not db_path.exists():
        return {}
    init_db(db_path)
    conn = connect(db_path)
    try:
        rows = conn.execute("SELECT skill_id, weight FROM skill_weights").fetchall()
    finally:
        conn.close()
    return {r[0]: float(r[1]) for r in rows}


def update_skill_weights(db_path: Path) -> int:
    """Recompute weights from per-axis sums and denominators.

    Ratios are sum(numerator)/sum(denominator), never an average of per-row
    means. Axes with a zero denominator are excluded instead of nulling the
    result. Feedback is weighted by feedback rows only.
    """
    init_db(db_path)
    now = datetime.now(timezone.utc).isoformat()
    updated = 0
    conn = connect(db_path, isolation_level=None)
    try:
        rows = conn.execute(
            """SELECT skill_id,
                      SUM(COALESCE(judge_corr, 0)), COUNT(judge_corr),
                      SUM(COALESCE(judge_slop, 0)), COUNT(judge_slop),
                      SUM(COALESCE(judge_scope, 0)), COUNT(judge_scope),
                      SUM(CASE feedback WHEN 1 THEN 1 WHEN -1 THEN -1 ELSE 0 END),
                      COUNT(feedback)
               FROM executions
               GROUP BY skill_id
               HAVING COUNT(judge_corr) + COUNT(judge_slop) + COUNT(judge_scope)
                    + COUNT(feedback) > 0"""
        ).fetchall()
        for (
            skill_id,
            corr_sum,
            corr_n,
            slop_sum,
            slop_n,
            scope_sum,
            scope_n,
            feedback_sum,
            feedback_n,
        ) in rows:
            axis_means = [
                axis_sum / axis_n
                for axis_sum, axis_n in (
                    (corr_sum, corr_n),
                    (slop_sum, slop_n),
                    (scope_sum, scope_n),
                )
                if axis_n
            ]
            base = (sum(axis_means) / len(axis_means) / 10.0) if axis_means else 0.5
            feedback_mean = (float(feedback_sum or 0) / feedback_n) if feedback_n else 0.0
            weight = 0.8 + 0.4 * base + 0.05 * feedback_mean
            weight = max(0.6, min(1.4, weight))
            samples = corr_n + slop_n + scope_n + feedback_n
            conn.execute(
                """INSERT INTO skill_weights (skill_id, weight, samples, updated)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(skill_id) DO UPDATE SET
                     weight=excluded.weight, samples=excluded.samples, updated=excluded.updated""",
                (skill_id, weight, samples, now),
            )
            updated += 1
    finally:
        conn.close()
    return updated


def learn(db_path: Path) -> dict:
    """Analyze execution log, extract trigger word patterns, write instincts.

    Each instinct also gets an Engram-style N-gram hash so future lookups can
    be O(1) via `engram_lookup()`.

    Returns summary of what was learned.
    """
    init_db(db_path)
    results = {
        "new_instincts": 0,
        "updated_instincts": 0,
        "patterns_found": [],
        "weights_updated": update_skill_weights(db_path),
    }

    with closing(connect(db_path)) as conn:
        rows = conn.execute(
            """SELECT skill_id, prompt, feedback, id FROM executions
               WHERE feedback IS NOT NULL AND success = 1
               ORDER BY id DESC LIMIT 200"""
        ).fetchall()

    if not rows:
        return results

    # Group by skill: collect keywords from successful + positive-feedback prompts
    skill_keywords: dict[str, Counter] = defaultdict(Counter)
    skill_prompts: dict[str, list[str]] = defaultdict(list)
    for skill_id, prompt, feedback, _eid in rows:
        if feedback != 1:
            continue
        words = re.findall(r"[a-z]{3,}", prompt.lower())
        skill_keywords[skill_id].update(
            w
            for w in words
            if w
            not in {
                "the",
                "and",
                "for",
                "that",
                "this",
                "with",
                "from",
                "how",
                "what",
                "when",
                "why",
                "where",
                "which",
                "your",
                "have",
                "will",
                "can",
                "are",
                "not",
                "but",
                "all",
                "was",
                "out",
                "use",
            }
        )
        skill_prompts[skill_id].append(prompt)

    now = datetime.now(timezone.utc).isoformat()
    for skill_id, counter in skill_keywords.items():
        top = counter.most_common(5)
        tokens = [w for w, _c in top]
        pattern = " or ".join(tokens) if tokens else ""
        if not pattern:
            continue
        # Evidence = distinct positive-feedback executions for this skill.
        evidence = len(skill_prompts[skill_id])
        # Engram hashes from the first usable positive prompt for this skill
        hashes = ("", "", "")
        for prompt in skill_prompts[skill_id]:
            candidate = ngram_hashes(prompt)
            if candidate[0]:
                hashes = candidate
                break

        with closing(connect(db_path)) as conn:
            existing = conn.execute(
                "SELECT id, confidence, samples FROM instincts WHERE source_skill_id = ? AND trigger_pattern = ?",
                (skill_id, pattern),
            ).fetchone()
            if existing:
                conn.execute(
                    """UPDATE instincts
                       SET confidence = ?, samples = ?, last_seen = ?,
                           ngram_hash = COALESCE(?, ngram_hash),
                           ngram_hash2 = COALESCE(?, ngram_hash2),
                           ngram_hash3 = COALESCE(?, ngram_hash3)
                       WHERE id = ?""",
                    (
                        min(
                            1.0,
                            0.3 + 0.1 * max(int(existing[2] or 0), evidence),
                        ),
                        max(int(existing[2] or 0), evidence),
                        now,
                        hashes[0] or None,
                        hashes[1] or None,
                        hashes[2] or None,
                        existing[0],
                    ),
                )
                results["updated_instincts"] += 1
            else:
                conn.execute(
                    """INSERT INTO instincts
                    (source_skill_id, trigger_pattern, ngram_hash, ngram_hash2,
                     ngram_hash3, confidence, samples, created, last_seen, approved,
                     scope, project_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'global', NULL)""",
                    (
                        skill_id,
                        pattern,
                        hashes[0] or None,
                        hashes[1] or None,
                        hashes[2] or None,
                        min(1.0, 0.3 + 0.1 * evidence),
                        max(1, evidence),
                        now,
                        now,
                    ),
                )
                results["new_instincts"] += 1
                results["patterns_found"].append(
                    {
                        "skill": skill_id,
                        "pattern": pattern,
                        "ngram_hash": hashes[0],
                    }
                )

    return results


def learn_scoped(db_path: Path, *, scope: str = "project", project_id: str | None = None) -> dict:
    """Derive evidence-weighted instincts from the observation ledger.

    Confidence is the Beta(1,1) posterior mean:
    (successes + 1) / (successes + failures + 2).
    """
    if scope not in ("project", "global"):
        raise ValueError("scope must be 'project' or 'global'")
    init_db(db_path)
    pid = current_project_id(project_id) if scope == "project" else None
    results = {
        "new_instincts": 0,
        "updated_instincts": 0,
        "patterns_found": [],
        "scope": scope,
        "project_id": pid,
    }

    conn = connect(db_path)
    try:
        if scope == "project":
            rows = conn.execute(
                """SELECT skill_id, prompt_excerpt, outcome, judge_verdict
                   FROM observations WHERE project_id = ?
                   ORDER BY id DESC LIMIT 500""",
                (pid,),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT skill_id, prompt_excerpt, outcome, judge_verdict
                   FROM observations ORDER BY id DESC LIMIT 500"""
            ).fetchall()
    finally:
        conn.close()

    if not rows:
        return results

    stats: dict[str, dict] = defaultdict(
        lambda: {"successes": 0, "failures": 0, "prompts": [], "verdicts": []}
    )
    for skill_id, excerpt, outcome, verdict in rows:
        bucket = stats[skill_id]
        if outcome == "success":
            bucket["successes"] += 1
        else:
            bucket["failures"] += 1
        bucket["prompts"].append(excerpt or "")
        if verdict:
            bucket["verdicts"].append(verdict)

    now = datetime.now(timezone.utc).isoformat()
    stop = {
        "the",
        "and",
        "for",
        "that",
        "this",
        "with",
        "from",
        "how",
        "what",
        "when",
        "why",
        "where",
        "which",
        "your",
        "have",
        "will",
        "can",
        "are",
        "not",
        "but",
        "all",
        "was",
        "out",
        "use",
    }
    for skill_id, bucket in stats.items():
        counter: Counter = Counter()
        for prompt in bucket["prompts"]:
            counter.update(w for w in re.findall(r"[a-z]{3,}", prompt.lower()) if w not in stop)
        tokens = [w for w, _c in counter.most_common(5)]
        pattern = " or ".join(tokens)
        if not pattern:
            continue
        hashes = ("", "", "")
        for prompt in bucket["prompts"]:
            candidate = ngram_hashes(prompt)
            if candidate[0]:
                hashes = candidate
                break
        successes = bucket["successes"]
        failures = bucket["failures"]
        confidence = (successes + 1.0) / (successes + failures + 2.0)
        evidence = max(1, successes + failures)

        conn = connect(db_path, isolation_level=None)
        try:
            if scope == "project":
                existing = conn.execute(
                    """SELECT id FROM instincts
                       WHERE source_skill_id = ? AND trigger_pattern = ?
                         AND scope = 'project' AND project_id = ?""",
                    (skill_id, pattern, pid),
                ).fetchone()
            else:
                existing = conn.execute(
                    """SELECT id FROM instincts
                       WHERE source_skill_id = ? AND trigger_pattern = ?
                         AND scope = 'global' AND project_id IS NULL""",
                    (skill_id, pattern),
                ).fetchone()
            if existing:
                conn.execute(
                    """UPDATE instincts
                       SET confidence = ?, samples = ?, successes = ?, failures = ?,
                           evidence_count = ?, ngram_hash = COALESCE(?, ngram_hash),
                           ngram_hash2 = COALESCE(?, ngram_hash2),
                           ngram_hash3 = COALESCE(?, ngram_hash3),
                           last_seen = ?
                       WHERE id = ?""",
                    (
                        confidence,
                        evidence,
                        successes,
                        failures,
                        evidence,
                        hashes[0] or None,
                        hashes[1] or None,
                        hashes[2] or None,
                        now,
                        existing[0],
                    ),
                )
                results["updated_instincts"] += 1
            else:
                conn.execute(
                    """INSERT INTO instincts
                    (source_skill_id, trigger_pattern, ngram_hash, ngram_hash2,
                     ngram_hash3, confidence, samples, created, last_seen, approved,
                     scope, project_id, successes, failures, evidence_count)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)""",
                    (
                        skill_id,
                        pattern,
                        hashes[0] or None,
                        hashes[1] or None,
                        hashes[2] or None,
                        confidence,
                        evidence,
                        now,
                        now,
                        scope,
                        pid,
                        successes,
                        failures,
                        evidence,
                    ),
                )
                results["new_instincts"] += 1
                results["patterns_found"].append(
                    {
                        "skill": skill_id,
                        "pattern": pattern,
                        "scope": scope,
                        "confidence": round(confidence, 4),
                        "successes": successes,
                        "failures": failures,
                    }
                )
        finally:
            conn.close()

    return results
