"""Project identity and request idempotency records."""

from __future__ import annotations

import hashlib
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .connections import connect
from .migrations import init_db


def current_project_id(explicit: str | None = None) -> str:
    """Stable project key: explicit override, env var, or cwd digest."""
    if explicit:
        return explicit
    env = os.environ.get("AGENT_FOUNDRY_PROJECT_ID")
    if env:
        return env
    return hashlib.sha256(str(Path.cwd()).encode("utf-8")).hexdigest()[:12]


def claim_request(
    db_path: Path,
    *,
    request_id: str,
    project_id: str,
    payload_digest: str,
    stale_seconds: int = 900,
) -> dict:
    """Claim one caller request id before any provider dispatch.

    Returns a dict whose state is one of claimed, running, completed, conflict,
    uncertain or result_unavailable. The unique (project_id, request_id) row
    makes duplicate local dispatch impossible; it is not a billing guarantee.
    """
    if not request_id:
        raise ValueError("request_id is required")
    init_db(db_path)
    project = project_id or ""
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    stale = (now - timedelta(seconds=max(0, stale_seconds))).isoformat()
    conn = connect(db_path, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """SELECT id, payload_digest, state, execution_id, error, updated
               FROM request_keys
               WHERE project_id = ? AND request_id = ?""",
            (project, request_id),
        ).fetchone()
        if row is None:
            cur = conn.execute(
                """INSERT INTO request_keys
                   (request_id, project_id, payload_digest, state,
                    execution_id, error, created, updated)
                   VALUES (?, ?, ?, 'running', NULL, NULL, ?, ?)""",
                (request_id, project, payload_digest, now_iso, now_iso),
            )
            conn.execute("COMMIT")
            return {
                "state": "claimed",
                "record_id": int(cur.lastrowid),
                "execution_id": None,
                "error": None,
            }
        record_id, stored_digest, state, execution_id, error, updated = row
        if stored_digest != payload_digest:
            conn.execute("COMMIT")
            return {
                "state": "conflict",
                "record_id": record_id,
                "execution_id": execution_id,
                "error": (
                    "request_id was already used with a different payload; "
                    "use a new request_id for different work"
                ),
            }
        if state == "running" and updated is not None and updated < stale:
            conn.execute("COMMIT")
            return {
                "state": "uncertain",
                "record_id": record_id,
                "execution_id": execution_id,
                "error": (
                    "a previous dispatch for this request_id did not finish; "
                    "the remote outcome is uncertain, so it is not re-dispatched"
                ),
            }
        conn.execute("COMMIT")
        return {
            "state": state,
            "record_id": record_id,
            "execution_id": execution_id,
            "error": error,
        }
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def complete_request(
    db_path: Path,
    *,
    request_id: str,
    project_id: str,
    state: str = "completed",
    execution_id: int | None = None,
    error: str | None = None,
) -> bool:
    """Record the terminal state of a claimed request id."""
    if state not in ("completed", "failed", "result_unavailable"):
        raise ValueError("state must be completed, failed, or result_unavailable")
    init_db(db_path)
    conn = connect(db_path, isolation_level=None)
    try:
        cur = conn.execute(
            """UPDATE request_keys
                  SET state = ?, execution_id = COALESCE(?, execution_id),
                      error = ?, updated = ?
                WHERE project_id = ? AND request_id = ?""",
            (
                state,
                execution_id,
                error,
                datetime.now(timezone.utc).isoformat(),
                project_id or "",
                request_id,
            ),
        )
        return cur.rowcount > 0
    finally:
        conn.close()


def get_request(db_path: Path, *, request_id: str, project_id: str) -> dict | None:
    """Return the stored request identity row, if any."""
    if not db_path.exists():
        return None
    init_db(db_path)
    conn = connect(db_path)
    try:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            """SELECT * FROM request_keys
               WHERE project_id = ? AND request_id = ?""",
            (project_id or "", request_id),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None
