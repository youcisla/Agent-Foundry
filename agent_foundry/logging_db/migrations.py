"""Create-or-migrate entry point and schema version bookkeeping."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .connections import connect
from .schema import MIGRATIONS, SCHEMA, SCHEMA_VERSION


def _stored_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()
    return int(row[0]) if row else 0


def _set_version(conn: sqlite3.Connection, version: int) -> None:
    conn.execute(
        "INSERT INTO schema_meta(key, value) VALUES ('schema_version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(version),),
    )


def init_db(db_path: Path) -> None:
    """Create or migrate the database. Additive only; refuses future versions.

    A current database is accepted after one SELECT: ordinary reads never
    rewrite schema metadata. WAL is enabled when this call creates the file;
    existing databases keep their journal mode.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path, isolation_level=None)
    try:
        has_meta = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_meta'"
        ).fetchone()
        stored = _stored_version(conn) if has_meta else 0
        if stored > SCHEMA_VERSION:
            raise RuntimeError(
                f"database schema version {stored} is newer than supported "
                f"{SCHEMA_VERSION}; upgrade agent-foundry"
            )
        if stored == SCHEMA_VERSION:
            return
        fresh = (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='executions'"
            ).fetchone()
            is None
        )

        conn.executescript(SCHEMA)
        try:
            conn.execute("BEGIN IMMEDIATE")
            if fresh:
                _set_version(conn, SCHEMA_VERSION)
            else:
                for version, sql in MIGRATIONS:
                    if version <= stored:
                        continue
                    try:
                        conn.execute(sql)
                    except sqlite3.OperationalError as exc:
                        message = str(exc).lower()
                        if (
                            "duplicate column name" not in message
                            and "already exists" not in message
                        ):
                            raise
                _set_version(conn, SCHEMA_VERSION)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        if fresh:
            try:  # Local files benefit; network filesystems may not support WAL.
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                pass
    finally:
        conn.close()
