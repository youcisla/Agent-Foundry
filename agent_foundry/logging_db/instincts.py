"""Instinct explanation, clustering, proposals and approval helpers."""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

from .connections import connect
from .migrations import init_db


def explain_instinct(db_path: Path, instinct_id: int) -> dict | None:
    """Return one instinct plus the observations that support it."""
    init_db(db_path)
    conn = connect(db_path, isolation_level=None)
    try:
        row = conn.execute(
            """SELECT id, source_skill_id, trigger_pattern, confidence, samples,
                      approved, scope, project_id, successes, failures, evidence_count
               FROM instincts WHERE id = ?""",
            (instinct_id,),
        ).fetchone()
        if not row:
            return None
        obs = conn.execute(
            """SELECT id, timestamp, outcome, judge_verdict, cost_usd, prompt_excerpt
               FROM observations WHERE skill_id = ?
               ORDER BY id DESC LIMIT 20""",
            (row[1],),
        ).fetchall()
    finally:
        conn.close()
    return {
        "id": row[0],
        "skill": row[1],
        "pattern": row[2],
        "confidence": row[3],
        "samples": row[4],
        "approved": bool(row[5]),
        "scope": row[6],
        "project_id": row[7],
        "successes": row[8],
        "failures": row[9],
        "evidence_count": row[10],
        "confidence_formula": "(successes + 1) / (successes + failures + 2)",
        "observations": [
            {
                "id": o[0],
                "timestamp": o[1],
                "outcome": o[2],
                "judge_verdict": o[3],
                "cost_usd": o[4],
                "excerpt": o[5],
            }
            for o in obs
        ],
    }


def _overlap(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def cluster_instincts(
    db_path: Path, *, min_overlap: float = 0.5, min_shared: int = 2
) -> list[dict]:
    """Group instincts whose trigger keywords overlap enough to suggest a skill."""
    init_db(db_path)
    conn = connect(db_path, isolation_level=None)
    try:
        rows = conn.execute(
            """SELECT id, source_skill_id, trigger_pattern, confidence, samples,
                      scope, successes, failures
               FROM instincts ORDER BY confidence DESC"""
        ).fetchall()
    finally:
        conn.close()

    items = []
    for row in rows:
        words = {w for w in re.split(r"[^a-z0-9]+", row[2].lower()) if len(w) >= 3}
        items.append(
            {
                "id": row[0],
                "skill": row[1],
                "pattern": row[2],
                "confidence": row[3],
                "samples": row[4],
                "scope": row[5],
                "successes": row[6],
                "failures": row[7],
                "words": words,
            }
        )

    parent = list(range(len(items)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            shared = items[i]["words"] & items[j]["words"]
            if (
                len(shared) >= min_shared
                and _overlap(items[i]["words"], items[j]["words"]) >= min_overlap
            ):
                union(i, j)

    groups: dict[int, list[dict]] = defaultdict(list)
    for i, item in enumerate(items):
        groups[find(i)].append(item)

    out: list[dict] = []
    for members in groups.values():
        if len(members) < 2:
            continue
        shared = set.intersection(*(m["words"] for m in members))
        if not shared:
            shared = set.intersection(*(m["words"] for m in members[:2]))
        keywords = sorted(shared)[:6]
        out.append(
            {
                "suggested_name": "-".join(keywords[:3]) or f"{members[0]['skill']}-cluster",
                "keywords": keywords,
                "members": [{k: v for k, v in m.items() if k != "words"} for m in members],
            }
        )
    return out


def write_proposals(groups: list[dict], out_dir: Path) -> list[str]:
    """Write one reviewable Markdown proposal per cluster. Never writes skills."""
    out_dir = out_dir.expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    paths: list[str] = []
    for group in groups:
        slug = re.sub(r"[^a-z0-9-]+", "-", group["suggested_name"].lower()).strip("-")
        path = out_dir / f"proposal-{slug or 'cluster'}.md"
        lines = [
            "# Skill Patch Proposal",
            "",
            "Human review required. This file is generated from instincts; it does not modify any skill.",
            "",
            f"- Suggested name: `{group['suggested_name']}`",
            f"- Shared keywords: {', '.join(group['keywords']) or '(none)'}",
            "",
            "| Instinct | Skill | Pattern | Confidence | Evidence |",
            "|---|---|---|---|---|",
        ]
        for m in group["members"]:
            lines.append(
                f"| {m['id']} | {m['skill']} | {m['pattern']} | "
                f"{m['confidence']:.2f} | {m['successes']}+/{m['failures']}- |"
            )
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        paths.append(str(path))
    return paths


def list_instincts(db_path: Path, approved_only: bool = False) -> list[dict]:
    """Return instincts as dicts."""
    init_db(db_path)
    conn = connect(db_path, isolation_level=None)
    try:
        cols = (
            "id, source_skill_id, trigger_pattern, confidence, samples, "
            "approved, scope, project_id, successes, failures, evidence_count"
        )
        if approved_only:
            rows = conn.execute(
                f"SELECT {cols} FROM instincts WHERE approved = 1 ORDER BY confidence DESC"
            ).fetchall()
        else:
            rows = conn.execute(f"SELECT {cols} FROM instincts ORDER BY confidence DESC").fetchall()
    finally:
        conn.close()
    return [
        {
            "id": r[0],
            "skill": r[1],
            "pattern": r[2],
            "confidence": r[3],
            "samples": r[4],
            "approved": bool(r[5]),
            "scope": r[6],
            "project_id": r[7],
            "successes": r[8],
            "failures": r[9],
            "evidence_count": r[10],
        }
        for r in rows
    ]


def approve_instinct(db_path: Path, instinct_id: int) -> bool:
    init_db(db_path)
    conn = connect(db_path, isolation_level=None)
    try:
        cur = conn.execute("UPDATE instincts SET approved = 1 WHERE id = ?", (instinct_id,))
        return cur.rowcount > 0
    finally:
        conn.close()
