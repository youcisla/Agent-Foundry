import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class DbLifecycleTests(unittest.TestCase):
    def test_child_process_open_prune_close(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            code = (
                "from pathlib import Path;"
                "from agent_foundry.logging_db import init_db, prune_db;"
                f"db=Path(r'{db}');"
                "init_db(db); prune_db(db, older_than_days=30, dry_run=True);"
                "init_db(db); print('ok')"
            )
            result = subprocess.run(
                [sys.executable, "-c", code],
                cwd=ROOT,
                capture_output=True,
                check=False,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("ok", result.stdout)

    def test_bench_refresh_and_compare(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            baseline = Path(d) / "baseline.json"
            from agent_foundry.logging_db import init_db
            from agent_foundry.perf_cache import record_sample

            init_db(db)
            record_sample(
                db,
                model="m",
                skill_id="s",
                queue_depth=1,
                duration_ms=100,
                success=True,
            )
            refresh = subprocess.run(
                [
                    sys.executable,
                    "scripts/foundry-bench.py",
                    "--db",
                    str(db),
                    "--baseline",
                    str(baseline),
                    "--refresh-baseline",
                    "--min-samples",
                    "1",
                ],
                cwd=ROOT,
                capture_output=True,
                check=False,
                text=True,
                timeout=30,
            )
            self.assertEqual(refresh.returncode, 0, refresh.stderr)
            data = json.loads(baseline.read_text())
            self.assertIn("m|s|1", data)
            check = subprocess.run(
                [
                    sys.executable,
                    "scripts/foundry-bench.py",
                    "--db",
                    str(db),
                    "--baseline",
                    str(baseline),
                    "--min-samples",
                    "1",
                ],
                cwd=ROOT,
                capture_output=True,
                check=False,
                text=True,
                timeout=30,
            )
            self.assertEqual(check.returncode, 0, check.stderr)


class DbOwnershipTests(unittest.TestCase):
    def test_reads_do_not_rewrite_schema_metadata(self):
        import sqlite3

        from agent_foundry.logging_db import (
            SCHEMA_VERSION,
            engram_lookup,
            get_stats,
            init_db,
            log_execution,
        )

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
            conn = sqlite3.connect(str(db))
            before = conn.execute("SELECT key, value FROM schema_meta ORDER BY key").fetchall()
            conn.close()
            init_db(db)
            engram_lookup(db, "some prompt with enough words for trigrams")
            get_stats(db)
            conn = sqlite3.connect(str(db))
            after = conn.execute("SELECT key, value FROM schema_meta ORDER BY key").fetchall()
            conn.close()
            self.assertEqual(before, after)
            self.assertEqual(after, [("schema_version", str(SCHEMA_VERSION))])

    def test_future_version_refused_before_schema_writes(self):
        import sqlite3

        from agent_foundry.logging_db import SCHEMA_VERSION, init_db, log_execution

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
            conn = sqlite3.connect(str(db))
            conn.execute(
                "UPDATE schema_meta SET value = ? WHERE key = 'schema_version'",
                (str(SCHEMA_VERSION + 5),),
            )
            conn.commit()
            tables_before = sorted(
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            )
            version_before = conn.execute(
                "SELECT value FROM schema_meta WHERE key='schema_version'"
            ).fetchone()
            conn.close()
            with self.assertRaises(RuntimeError):
                init_db(db)
            conn = sqlite3.connect(str(db))
            tables_after = sorted(
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            )
            version_after = conn.execute(
                "SELECT value FROM schema_meta WHERE key='schema_version'"
            ).fetchone()
            conn.close()
            self.assertEqual(tables_before, tables_after)
            self.assertEqual(version_before, version_after)

    def test_fresh_database_uses_wal(self):
        import sqlite3

        from agent_foundry.logging_db import init_db

        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            init_db(db)
            conn = sqlite3.connect(str(db))
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            conn.close()
            self.assertEqual(mode.lower(), "wal")
