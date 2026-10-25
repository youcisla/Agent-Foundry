"""N10: project-scoped learning and idempotent evidence.

Covers the engram project predicate, explicit project identity from transports,
and repeated learning without new evidence.
"""

from __future__ import annotations

import dataclasses
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_foundry.config import Config
from agent_foundry.executor import execute
from agent_foundry.indexer import build_index, write_index
from agent_foundry.logging_db import (
    _ngram_hashes,
    engram_lookup,
    init_db,
    learn,
)
from agent_foundry.models import ExecuteRequest, LoopRequest

ROOT = Path(__file__).resolve().parent.parent


def _cfg(tmp: Path) -> Config:
    index_path = tmp / "index.json"
    write_index(build_index(ROOT / "skills"), index_path)
    base = Config()
    core = dataclasses.replace(
        base.core, index_path=str(index_path), skills_dir=str(ROOT / "skills")
    )
    return dataclasses.replace(base, core=core)


def _seed_instinct(
    db: Path,
    *,
    prompt: str,
    skill_id: str,
    scope: str,
    project_id: str | None,
    confidence: float = 0.9,
    samples: int = 5,
) -> None:
    heads = _ngram_hashes(prompt)
    conn = sqlite3.connect(db)
    try:
        conn.execute(
            """INSERT INTO instincts
               (source_skill_id, trigger_pattern, ngram_hash, ngram_hash2,
                ngram_hash3, confidence, samples, created, last_seen, approved,
                scope, project_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, '', '', 1, ?, ?)""",
            (
                skill_id,
                "trigger words",
                heads[0],
                heads[1],
                heads[2],
                confidence,
                samples,
                scope,
                project_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()


class EngramProjectScopeTests(unittest.TestCase):
    def test_project_rows_never_leak(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            init_db(db)
            prompt = "design rest api pagination cursor"
            _seed_instinct(
                db,
                prompt=prompt,
                skill_id="global-skill",
                scope="global",
                project_id=None,
            )
            _seed_instinct(
                db,
                prompt=prompt,
                skill_id="other-project",
                scope="project",
                project_id="p2",
            )
            # No row for p1 yet: only the explicit global record is eligible.
            hit = engram_lookup(db, prompt, min_confidence=0.0, project_id="p1")
            self.assertIsNotNone(hit)
            self.assertNotEqual(hit["skill_id"], "other-project")
            self.assertEqual(hit["skill_id"], "global-skill")

            _seed_instinct(
                db,
                prompt=prompt,
                skill_id="own-project",
                scope="project",
                project_id="p1",
            )
            hit = engram_lookup(db, prompt, min_confidence=0.0, project_id="p1")
            self.assertEqual(hit["skill_id"], "own-project")
            hit_p2 = engram_lookup(db, prompt, min_confidence=0.0, project_id="p2")
            self.assertEqual(hit_p2["skill_id"], "other-project")


class LearnEvidenceTests(unittest.TestCase):
    def _add_execution(self, db: Path, prompt: str) -> None:
        conn = sqlite3.connect(db)
        try:
            conn.execute(
                """INSERT INTO executions
                   (timestamp, skill_id, prompt, output, tokens_used,
                    duration_seconds, success, feedback)
                   VALUES ('2026-01-01T00:00:00+00:00', 'api-design', ?, 'ok',
                           10, 0.1, 1, 1)""",
                (prompt,),
            )
            conn.commit()
        finally:
            conn.close()

    def test_relearn_without_new_evidence_is_unchanged(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            init_db(db)
            self._add_execution(db, "design rest api pagination cursor")
            self._add_execution(db, "design rest api pagination cursor")
            learn(db)
            conn = sqlite3.connect(db)
            try:
                first = conn.execute("SELECT samples, confidence FROM instincts").fetchall()
            finally:
                conn.close()
            self.assertEqual(len(first), 1)
            learn(db)
            conn = sqlite3.connect(db)
            try:
                second = conn.execute("SELECT samples, confidence FROM instincts").fetchall()
            finally:
                conn.close()
            self.assertEqual(first, second, "relearning must not invent evidence")

            self._add_execution(db, "design rest api pagination cursor")
            learn(db)
            conn = sqlite3.connect(db)
            try:
                third = conn.execute("SELECT samples, confidence FROM instincts").fetchall()
            finally:
                conn.close()
            self.assertGreater(third[0][0], second[0][0])

    def test_legacy_rows_are_explicitly_global(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            init_db(db)
            self._add_execution(db, "design rest api pagination cursor")
            learn(db)
            conn = sqlite3.connect(db)
            try:
                row = conn.execute("SELECT scope, project_id FROM instincts").fetchone()
            finally:
                conn.close()
            self.assertEqual(row, ("global", None))


class ProjectTransportTests(unittest.TestCase):
    def test_execute_carries_explicit_project_identity(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            cfg = _cfg(tmp)
            db = tmp / "log.db"
            with patch("agent_foundry.executor.complete", return_value=("answer", 5, 0.0)):
                execute(
                    ExecuteRequest(
                        skill_id="generic-reasoning",
                        prompt="hello",
                        project_id="proj-explicit",
                    ),
                    model=cfg.core.default_llm,
                    skill_paths={},
                    db_path=db,
                )
            conn = sqlite3.connect(db)
            try:
                row = conn.execute("SELECT project_id FROM observations").fetchone()
            finally:
                conn.close()
            self.assertEqual(row[0], "proj-explicit")

    def test_loop_carries_explicit_project_identity(self):
        from agent_foundry.loop import run_loop

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            cfg = _cfg(tmp)
            db = tmp / "log.db"
            with patch("agent_foundry.executor.complete", return_value=("answer", 5, 0.0)):
                run_loop(
                    LoopRequest(prompt="hello", project_id="loop-project"),
                    cfg=cfg,
                    db_path=db,
                )
            conn = sqlite3.connect(db)
            try:
                row = conn.execute("SELECT project_id FROM observations").fetchone()
            finally:
                conn.close()
            self.assertEqual(row[0], "loop-project")


if __name__ == "__main__":
    unittest.main()
