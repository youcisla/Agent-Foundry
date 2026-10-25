"""Loop sessions and their optimistic claim protocol."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .connections import connect
from .migrations import init_db


def create_loop_session(
    db_path: Path, prompt: str, skill_id: str, history: list | None = None
) -> int:
    init_db(db_path)
    now = datetime.now(timezone.utc).isoformat()
    conn = connect(db_path, isolation_level=None)
    try:
        cur = conn.execute(
            """INSERT INTO loop_sessions
               (prompt, skill_id, status, turns, history_json, created, updated)
               VALUES (?, ?, 'running', 0, ?, ?, ?)""",
            (
                prompt,
                skill_id,
                json.dumps(history, ensure_ascii=False) if history is not None else None,
                now,
                now,
            ),
        )
        return int(cur.lastrowid)
    finally:
        conn.close()


def update_loop_session(
    db_path: Path,
    session_id: int,
    *,
    status: str | None = None,
    output: str | None = None,
    increment_turn: bool = False,
    history: list | None = None,
) -> None:
    init_db(db_path)
    now = datetime.now(timezone.utc).isoformat()
    conn = connect(db_path, isolation_level=None)
    try:
        if status is not None:
            conn.execute(
                "UPDATE loop_sessions SET status = ?, updated = ? WHERE id = ?",
                (status, now, session_id),
            )
        if output is not None:
            conn.execute(
                "UPDATE loop_sessions SET output = ?, updated = ? WHERE id = ?",
                (output, now, session_id),
            )
        if history is not None:
            conn.execute(
                "UPDATE loop_sessions SET history_json = ?, updated = ? WHERE id = ?",
                (json.dumps(history, ensure_ascii=False), now, session_id),
            )
        if increment_turn:
            conn.execute(
                "UPDATE loop_sessions SET turns = turns + 1, updated = ? WHERE id = ?",
                (now, session_id),
            )
    finally:
        conn.close()


def get_loop_session(db_path: Path, session_id: int) -> dict | None:
    if not db_path.exists():
        return None
    init_db(db_path)
    conn = connect(db_path)
    try:
        row = conn.execute(
            """SELECT id, prompt, skill_id, status, turns, output, history_json,
                      created, updated, revision, claim_id, claim_expires
               FROM loop_sessions WHERE id = ?""",
            (session_id,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    try:
        history = json.loads(row[6]) if row[6] else []
    except (TypeError, ValueError):
        history = []
    return {
        "id": row[0],
        "prompt": row[1],
        "skill_id": row[2],
        "status": row[3],
        "turns": row[4],
        "output": row[5],
        "history": history,
        "created": row[7],
        "updated": row[8],
        "revision": row[9],
        "claim_id": row[10],
        "claim_expires": row[11],
    }


def claim_loop_session(
    db_path: Path,
    session_id: int,
    expected_revision: int,
    claim_id: str,
    *,
    ttl_seconds: int = 300,
) -> bool:
    """Atomically claim one turn at `expected_revision`.

    Returns False when another turn holds a live claim or the revision moved.
    Claims are a local coordination guarantee, not remote exactly-once.
    """
    init_db(db_path)
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    expires = (now + timedelta(seconds=max(30, ttl_seconds))).isoformat()
    conn = connect(db_path, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            """UPDATE loop_sessions
                  SET claim_id = ?, claim_expires = ?, updated = ?
                WHERE id = ? AND revision = ?
                  AND (claim_id IS NULL OR claim_expires IS NULL
                       OR claim_expires < ?)""",
            (claim_id, expires, now_iso, session_id, expected_revision, now_iso),
        )
        conn.execute("COMMIT")
        return cur.rowcount == 1
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def commit_loop_turn(
    db_path: Path,
    session_id: int,
    claim_id: str,
    *,
    status: str,
    output: str | None = None,
    history: list | None = None,
    increment_turn: bool = False,
) -> bool:
    """Commit turn state in one transaction; only the claim holder may write."""
    init_db(db_path)
    now = datetime.now(timezone.utc).isoformat()
    sets = [
        "status = ?",
        "updated = ?",
        "revision = revision + 1",
        "claim_id = NULL",
        "claim_expires = NULL",
    ]
    params: list[Any] = [status, now]
    if output is not None:
        sets.append("output = ?")
        params.append(output)
    if history is not None:
        sets.append("history_json = ?")
        params.append(json.dumps(history, ensure_ascii=False))
    if increment_turn:
        sets.append("turns = turns + 1")
    params.extend([session_id, claim_id])
    conn = connect(db_path, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            f"UPDATE loop_sessions SET {', '.join(sets)} WHERE id = ? AND claim_id = ?",
            params,
        )
        conn.execute("COMMIT")
        return cur.rowcount == 1
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def release_loop_claim(db_path: Path, session_id: int, claim_id: str) -> bool:
    """Release a claim without committing a turn (crash/abort path)."""
    init_db(db_path)
    conn = connect(db_path, isolation_level=None)
    try:
        cur = conn.execute(
            """UPDATE loop_sessions
                  SET claim_id = NULL, claim_expires = NULL, updated = ?
                WHERE id = ? AND claim_id = ?""",
            (datetime.now(timezone.utc).isoformat(), session_id, claim_id),
        )
        return cur.rowcount == 1
    finally:
        conn.close()


def repair_stale_sessions(db_path: Path, older_than_hours: int = 24) -> int:
    """Mark abandoned `running` sessions as failed. Returns rows changed."""
    if not db_path.exists():
        return 0
    init_db(db_path)
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=max(1, older_than_hours))).isoformat()
    conn = connect(db_path, isolation_level=None)
    try:
        cur = conn.execute(
            """UPDATE loop_sessions SET status = 'failed', updated = ?
               WHERE status = 'running' AND updated < ?""",
            (datetime.now(timezone.utc).isoformat(), cutoff),
        )
        return cur.rowcount
    finally:
        conn.close()
