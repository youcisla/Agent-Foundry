"""T21: retention covers every content-bearing class, including spill files."""

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from agent_foundry.logging_db import (
    SCHEMA_VERSION,
    create_loop_session,
    log_execution,
    prune_db,
    start_attempt,
)

OLD = "2000-01-01T00:00:00+00:00"


def _backdate(db: Path, table: str, column: str, where: str = "1=1") -> None:
    conn = sqlite3.connect(db)
    try:
        conn.execute(f"UPDATE {table} SET {column} = ? WHERE {where}", (OLD,))
        conn.commit()
    finally:
        conn.close()


def _count(db: Path, table: str) -> int:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        conn.close()


class RetentionClassTests(unittest.TestCase):
    def test_loop_sessions_and_attempts_are_pruned(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            sid = create_loop_session(db, "p", "s", history=[])
            start_attempt(db, skill_id="s", model="m", dedupe_hash="h", session_id=sid)
            _backdate(db, "loop_sessions", "updated")
            _backdate(db, "attempts", "updated")
            dry = prune_db(db, older_than_days=30, dry_run=True)
            self.assertEqual(dry["loop_sessions"], 1)
            self.assertEqual(dry["attempts"], 1)
            self.assertEqual(_count(db, "loop_sessions"), 1)
            real = prune_db(db, older_than_days=30)
            self.assertEqual(real["loop_sessions"], 1)
            self.assertEqual(real["attempts"], 1)
            self.assertEqual(_count(db, "loop_sessions"), 0)
            self.assertEqual(_count(db, "attempts"), 0)

    def test_instincts_prune_only_unapproved(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            log_execution(
                db,
                skill_id="s",
                prompt="p",
                output="o",
                tokens_used=1,
                duration_seconds=0.1,
                success=True,
            )
            conn = sqlite3.connect(db)
            try:
                for approved in (0, 1):
                    conn.execute(
                        """INSERT INTO instincts
                           (source_skill_id, trigger_pattern, confidence,
                            samples, created, last_seen, approved)
                           VALUES (?, ?, 0.5, 1, ?, ?, ?)""",
                        ("s", f"pattern-{approved}", OLD, OLD, approved),
                    )
                conn.commit()
            finally:
                conn.close()
            dry = prune_db(db, older_than_days=30, dry_run=True)
            self.assertEqual(dry["instincts"], 1)
            real = prune_db(db, older_than_days=30)
            self.assertEqual(real["instincts"], 1)
            self.assertEqual(_count(db, "instincts"), 1)
            conn = sqlite3.connect(db)
            try:
                remaining = conn.execute("SELECT approved FROM instincts").fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(remaining, 1)

    def test_class_override_skips_one_class(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            sid = create_loop_session(db, "p", "s", history=[])
            _backdate(db, "loop_sessions", "updated")
            counts = prune_db(db, older_than_days=30, class_days={"loop_sessions": 10000})
            self.assertEqual(counts["loop_sessions"], 0)
            self.assertEqual(_count(db, "loop_sessions"), 1)
            self.assertGreaterEqual(sid, 1)

    def test_schema_v9_adds_cost_and_call_columns(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            log_execution(
                db,
                skill_id="s",
                prompt="p",
                output="o",
                tokens_used=1,
                duration_seconds=0.1,
                success=True,
            )
            self.assertEqual(SCHEMA_VERSION, 10)
            conn = sqlite3.connect(db)
            try:
                columns = {r[1] for r in conn.execute("PRAGMA table_info(executions)")}
            finally:
                conn.close()
            self.assertIn("cost_status", columns)
            self.assertIn("calls_json", columns)


class SpillRetentionTests(unittest.TestCase):
    def _write(self, path: Path, age_days: int) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("artifact", encoding="utf-8")
        stamp = 946684800  # 2000-01-01
        os.utime(path, (stamp, stamp))

    def test_spill_dry_run_then_delete_inside_owned_root(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            root = Path(d) / "spill"
            old = root / "session-a" / "1.txt"
            new = root / "session-b" / "2.txt"
            self._write(old, 30)
            new.parent.mkdir(parents=True, exist_ok=True)
            new.write_text("fresh", encoding="utf-8")
            log_execution(
                db,
                skill_id="s",
                prompt="p",
                output="o",
                tokens_used=1,
                duration_seconds=0.1,
                success=True,
            )
            self.assertEqual(_count(db, "executions"), 1)
            dry = prune_db(db, older_than_days=30, dry_run=True, spill_root=root)
            self.assertEqual(dry["spill_artifacts"], 1)
            self.assertTrue(old.exists())
            real = prune_db(db, older_than_days=30, spill_root=root)
            self.assertEqual(real["spill_artifacts"], 1)
            self.assertFalse(old.exists())
            self.assertTrue(new.exists())

    def test_symlinks_are_never_followed(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            root = Path(d) / "spill"
            outside = Path(d) / "outside"
            self._write(outside / "keep.txt", 30)
            root.mkdir()
            log_execution(
                db,
                skill_id="s",
                prompt="p",
                output="o",
                tokens_used=1,
                duration_seconds=0.1,
                success=True,
            )
            try:
                os.symlink(outside, root / "linked-dir", target_is_directory=True)
                os.symlink(outside / "keep.txt", root / "linked-file.txt")
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable on this platform")
            counts = prune_db(db, older_than_days=30, spill_root=root)
            self.assertEqual(counts["spill_artifacts"], 0)
            self.assertTrue((outside / "keep.txt").exists())

    def test_missing_spill_root_is_reported_not_created(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            log_execution(
                db,
                skill_id="s",
                prompt="p",
                output="o",
                tokens_used=1,
                duration_seconds=0.1,
                success=True,
            )
            root = Path(d) / "absent"
            counts = prune_db(db, older_than_days=30, spill_root=root)
            self.assertEqual(counts["spill_artifacts"], 0)
            self.assertFalse(root.exists())


if __name__ == "__main__":
    unittest.main()
