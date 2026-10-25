"""Age-based pruning of database rows and spill directories."""

from __future__ import annotations

import os
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .connections import connect
from .migrations import init_db


def _prune_spill(root: Path, cutoff_ts: float, dry_run: bool) -> int:
    """Count/remove regular spill files older than the cutoff.

    Only the owned spill root is touched: symlinked directories and files are
    skipped, so cleanup can never escape it.
    """
    if root.is_symlink() or not root.is_dir():
        return 0
    removed = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]
        for name in filenames:
            path = Path(dirpath) / name
            try:
                st = path.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode) or st.st_mtime >= cutoff_ts:
                continue
            removed += 1
            if not dry_run:
                try:
                    path.unlink()
                except OSError:
                    removed -= 1
    return removed


def prune_db(
    db_path: Path,
    *,
    older_than_days: int,
    dry_run: bool = False,
    class_days: dict[str, int] | None = None,
    spill_root: Path | None = None,
) -> dict:
    """Delete content-bearing rows and spill files older than the cutoff.

    Retention classes: executions, observations, policy_decisions, perf_stats,
    loop_sessions, attempts, instincts (unapproved only; approved rows are
    user-curated learning and are never pruned), proposals (when that table
    exists) and spill_artifacts (only when `spill_root` is supplied). Counts
    are reported per class in dry-run and delete modes alike. This is local
    retention, not encryption: content already copied elsewhere is out of
    scope. Pruning is never automatic.
    """
    if older_than_days <= 0:
        raise ValueError("older_than_days must be > 0")
    overrides = class_days or {}
    counts: dict[str, int] = {
        "executions": 0,
        "observations": 0,
        "policy_decisions": 0,
        "perf_stats": 0,
        "loop_sessions": 0,
        "attempts": 0,
        "instincts": 0,
        "proposals": 0,
        "spill_artifacts": 0,
    }
    if db_path.exists():
        init_db(db_path)
        tables = {
            "executions": ("timestamp", "executions"),
            "observations": ("timestamp", "observations"),
            "policy_decisions": ("timestamp", "policy_decisions"),
            "perf_stats": ("updated", "perf_stats"),
            "loop_sessions": ("updated", "loop_sessions"),
            "attempts": ("updated", "attempts"),
            "instincts": ("last_seen", "instincts"),
        }
        conn = connect(db_path, isolation_level=None)
        try:
            # Future proposal tables are pruned only when they carry an age column.
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='proposals'"
            ).fetchone():
                columns = {r[1] for r in conn.execute("PRAGMA table_info(proposals)")}
                for candidate in ("updated", "created", "timestamp"):
                    if candidate in columns:
                        tables["proposals"] = (candidate, "proposals")
                        break
            for name, (column, table) in tables.items():
                days = int(overrides.get(name, older_than_days))
                if days <= 0:
                    continue
                cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
                where = f"{column} < ?"
                if name == "instincts":
                    where += " AND approved = 0"
                count = conn.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE {where}", (cutoff,)
                ).fetchone()[0]
                counts[name] = int(count or 0)
                if not dry_run and count:
                    conn.execute(f"DELETE FROM {table} WHERE {where}", (cutoff,))
        finally:
            conn.close()
    if spill_root is not None:
        days = int(overrides.get("spill_artifacts", older_than_days))
        if days > 0:
            cutoff_ts = (datetime.now(timezone.utc) - timedelta(days=days)).timestamp()
            counts["spill_artifacts"] = _prune_spill(Path(spill_root), cutoff_ts, dry_run)
    return counts
