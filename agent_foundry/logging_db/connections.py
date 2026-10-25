"""Connection policy shared by every database helper."""

from __future__ import annotations

import sqlite3
from pathlib import Path


def _connect(db_path: Path, *, isolation_level: str | None = None) -> sqlite3.Connection:
    """One connection policy: bounded lock wait for local files."""
    conn = sqlite3.connect(str(db_path), isolation_level=isolation_level, timeout=5.0)
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


# Package-internal alias: sibling modules use this name so they
# never import a private helper.
connect = _connect
