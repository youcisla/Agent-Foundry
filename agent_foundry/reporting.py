"""Read-only spend and reliability reporting over the local execution log.

This module owns actual-spend queries for the CLI: `cost-report --actual` and
`status --json` read `executions.cost_usd`, `cost_status`, `calls_json`,
`failure_kind`, and `judge_status` here instead of adding aggregation helpers
to `agent_foundry.logging_db`.

Contract:
- Read-only. The connection uses SQLite `mode=ro`; this module never creates,
  migrates, or writes the database.
- Content-free. Only metrics are read, never prompts or outputs.
- Additive shape. Reports carry `report_version`; new fields may be added.
- Honest costs. An execution whose cost provenance is `unknown` is reported in
  its own bucket with a count and is never folded into a $0 total.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPORT_VERSION = 1

_COST_STATUSES = ("reported", "estimated", "unknown")

_FULL_COLUMNS = (
    "id",
    "timestamp",
    "skill_id",
    "model",
    "cost_usd",
    "cost_status",
    "calls_json",
    "failure_kind",
    "judge_status",
    "success",
    "tokens_used",
)

_LEGACY_COLUMNS = (
    "id",
    "timestamp",
    "skill_id",
    "model",
    "cost_usd",
    "success",
    "tokens_used",
)


def _connect_readonly(db_path: Path) -> sqlite3.Connection | None:
    """Open an existing log database read-only; None when it is absent."""
    if not db_path.exists():
        return None
    try:
        uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
        return sqlite3.connect(uri, uri=True, timeout=2.0)
    except sqlite3.Error:
        return None


def _select_rows(
    conn: sqlite3.Connection,
    *,
    columns: tuple[str, ...],
    since: str | None,
    skill_id: str | None,
) -> list[dict[str, Any]] | None:
    sql = f"SELECT {', '.join(columns)} FROM executions"
    clauses: list[str] = []
    params: list[Any] = []
    if skill_id:
        clauses.append("skill_id = ?")
        params.append(skill_id)
    if since:
        clauses.append("timestamp >= ?")
        params.append(since)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id DESC"
    try:
        cursor = conn.execute(sql, params)
    except sqlite3.Error:
        return None
    names = [description[0] for description in cursor.description]
    return [dict(zip(names, row, strict=False)) for row in cursor.fetchall()]


def load_rows(
    db_path: Path, *, since: str | None = None, skill_id: str | None = None
) -> tuple[list[dict[str, Any]], bool]:
    """Load metric rows newest-first. Returns (rows, readable).

    Older schema versions are read through a reduced column set; missing
    provenance columns become None so they are reported as unknown, never free.
    """
    conn = _connect_readonly(db_path)
    if conn is None:
        return [], False
    try:
        rows = _select_rows(conn, columns=_FULL_COLUMNS, since=since, skill_id=skill_id)
        if rows is None:
            rows = _select_rows(conn, columns=_LEGACY_COLUMNS, since=since, skill_id=skill_id)
            if rows is None:
                return [], False
        return rows, True
    finally:
        conn.close()


def _parse_calls(raw: Any) -> list[dict[str, Any]]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [call for call in raw if isinstance(call, dict)]
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError):
        return []
    return [call for call in parsed if isinstance(call, dict)] if isinstance(parsed, list) else []


def _effective_cost_status(row: dict[str, Any]) -> str:
    """Prefer the stored provenance; legacy rows with no calls are unknown."""
    status = str(row.get("cost_status") or "").strip().lower()
    if status in _COST_STATUSES:
        return status
    return "reported" if _parse_calls(row.get("calls_json")) else "unknown"


def _day_of(timestamp: Any) -> str:
    text = str(timestamp or "")
    return text[:10] if len(text) >= 10 else "unknown"


def _empty_bucket() -> dict[str, Any]:
    return {
        "executions": 0,
        "successes": 0,
        "failures": 0,
        "known_cost_usd": 0.0,
        "unknown_cost_executions": 0,
        "cost_status_counts": {status: 0 for status in _COST_STATUSES},
        "tokens": 0,
    }


def _add_row(bucket: dict[str, Any], row: dict[str, Any], status: str) -> None:
    bucket["executions"] += 1
    success = bool(row.get("success"))
    bucket["successes" if success else "failures"] += 1
    bucket["cost_status_counts"][status] += 1
    bucket["tokens"] += int(row.get("tokens_used") or 0)
    if status == "unknown":
        bucket["unknown_cost_executions"] += 1
    else:
        bucket["known_cost_usd"] += float(row.get("cost_usd") or 0.0)


def _summarize_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    totals = _empty_bucket()
    totals["calls"] = 0
    totals["unknown_cost_calls"] = 0
    by_model: dict[str, dict[str, Any]] = {}
    by_skill: dict[str, dict[str, Any]] = {}
    by_day: dict[str, dict[str, Any]] = {}
    failure_kinds: dict[str, int] = {}
    judge_statuses: dict[str, int] = {}
    for row in rows:
        status = _effective_cost_status(row)
        _add_row(totals, row, status)
        model = str(row.get("model") or "(unrecorded)")
        bucket = by_model.setdefault(model, {"model": model, **_empty_bucket()})
        _add_row(bucket, row, status)
        skill = str(row.get("skill_id") or "(unrecorded)")
        bucket = by_skill.setdefault(skill, {"skill_id": skill, **_empty_bucket()})
        _add_row(bucket, row, status)
        day = _day_of(row.get("timestamp"))
        bucket = by_day.setdefault(day, {"day": day, **_empty_bucket()})
        _add_row(bucket, row, status)
        kind = row.get("failure_kind") or "none"
        failure_kinds[str(kind)] = failure_kinds.get(str(kind), 0) + 1
        judge = row.get("judge_status") or "not_judged"
        judge_statuses[str(judge)] = judge_statuses.get(str(judge), 0) + 1
        for call in _parse_calls(row.get("calls_json")):
            totals["calls"] += 1
            call_status = str(call.get("cost_status") or "").strip().lower()
            if call_status not in _COST_STATUSES:
                call_status = "unknown"
            if call_status == "unknown":
                totals["unknown_cost_calls"] += 1
    for entries in (by_model.values(), by_skill.values(), by_day.values()):
        for entry in entries:
            entry["known_cost_usd"] = round(entry["known_cost_usd"], 8)
    totals["known_cost_usd"] = round(totals["known_cost_usd"], 8)
    totals["success_rate"] = (
        round(totals["successes"] / totals["executions"], 4) if totals["executions"] else None
    )
    # "attempts" mirrors executions at the row level; per-call attempts are in calls.
    totals["attempts"] = totals["executions"]
    return {
        "totals": totals,
        "by_model": sorted(
            by_model.values(),
            key=lambda entry: (-entry["known_cost_usd"], -entry["executions"]),
        ),
        "by_skill": sorted(
            by_skill.values(),
            key=lambda entry: (-entry["known_cost_usd"], -entry["executions"]),
        ),
        "by_day": sorted(by_day.values(), key=lambda entry: entry["day"]),
        "reliability": {
            "failure_kind_counts": dict(sorted(failure_kinds.items())),
            "judge_status_counts": dict(sorted(judge_statuses.items())),
        },
    }


def actual_spend_report(
    db_path: Path, *, since: str | None = None, skill_id: str | None = None
) -> dict[str, Any]:
    """Content-free actual-spend report over the local execution log."""
    normalized_since = normalize_since(since)
    rows, readable = load_rows(db_path, since=normalized_since, skill_id=skill_id)
    report: dict[str, Any] = {
        "report_version": REPORT_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "db": str(db_path),
        "db_exists": db_path.exists(),
        "db_readable": readable,
        "since": normalized_since,
        "skill": skill_id or None,
    }
    summary = _summarize_rows(rows)
    report.update(summary)
    return report


def reliability_distributions(db_path: Path) -> dict[str, Any]:
    """Compact distributions for `status --json` (no per-row content)."""
    report = actual_spend_report(db_path)
    totals = report["totals"]
    return {
        "failure_kind": dict(sorted(report["reliability"]["failure_kind_counts"].items())),
        "cost_status": dict(sorted(totals["cost_status_counts"].items())),
        "judge_status": dict(sorted(report["reliability"]["judge_status_counts"].items())),
        "attempts": totals["executions"],
        "successes": totals["successes"],
        "failures": totals["failures"],
        "unknown_cost_executions": totals["unknown_cost_executions"],
        "known_cost_usd": totals["known_cost_usd"],
    }


def normalize_since(value: str | None) -> str | None:
    """Normalize --since into the UTC ISO prefix stored in the log.

    Accepts YYYY-MM-DD or an ISO date-time (naive values are treated as UTC).
    Raises ValueError so the CLI can report a usage error.
    """
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    candidate = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        try:
            parsed = datetime.strptime(text, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(
                f"invalid --since value {value!r}; use YYYY-MM-DD or ISO 8601"
            ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()
