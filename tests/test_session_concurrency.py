"""T16: session turns are transactional and conflict-aware."""

import dataclasses
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_foundry.config import Config
from agent_foundry.logging_db import (
    claim_loop_session,
    commit_loop_turn,
    create_loop_session,
    get_loop_session,
)
from agent_foundry.loop import resume_loop
from agent_foundry.models import LoopResumeRequest


def _fake_index():
    skill = type(
        "Skill",
        (),
        {
            "id": "generic-reasoning",
            "name": "Generic",
            "description": "generic",
            "location": "",
            "sha256": "",
            "estimated_token_cost": {"input": 1, "output": 1},
        },
    )()
    return type("Idx", (), {"skills": [skill], "skill_paths": {}})()


class SessionClaimTests(unittest.TestCase):
    def test_expired_claim_can_be_reclaimed(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            sid = create_loop_session(db, "p", "generic-reasoning", history=[])
            self.assertTrue(claim_loop_session(db, sid, 0, "a", ttl_seconds=30))
            self.assertFalse(claim_loop_session(db, sid, 0, "b", ttl_seconds=30))
            # Force expiry without waiting.
            import sqlite3

            conn = sqlite3.connect(str(db))
            conn.execute(
                "UPDATE loop_sessions SET claim_expires = ? WHERE id = ?",
                ("2000-01-01T00:00:00+00:00", sid),
            )
            conn.commit()
            conn.close()
            self.assertTrue(claim_loop_session(db, sid, 0, "b", ttl_seconds=30))

    def test_commit_requires_the_claim(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            sid = create_loop_session(db, "p", "generic-reasoning", history=[])
            self.assertTrue(claim_loop_session(db, sid, 0, "a"))
            self.assertFalse(commit_loop_turn(db, sid, "wrong", status="completed"))
            self.assertTrue(
                commit_loop_turn(db, sid, "a", status="completed", output="ok", increment_turn=True)
            )
            session = get_loop_session(db, sid)
            self.assertEqual(session["revision"], 1)
            self.assertEqual(session["turns"], 1)
            self.assertIsNone(session["claim_id"])

    def test_concurrent_resumes_dispatch_once(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            sid = create_loop_session(db, "p", "generic-reasoning", history=[])
            cfg = Config.load(Path(d) / "missing.toml")
            cfg = dataclasses.replace(
                cfg,
                core=dataclasses.replace(cfg.core, spill_enabled=False, policy_mode="off"),
            )
            calls = []
            barrier = threading.Barrier(2)
            lock = threading.Lock()

            def fake_complete(*args, **kwargs):
                with lock:
                    calls.append(1)
                time.sleep(0.2)
                return ("answer", 5, 0.0, "test-model", 1, {})

            results = []

            def worker():
                req = LoopResumeRequest(session_id=sid, prompt="next", expected_revision=0)
                with (
                    patch(
                        "agent_foundry.loop.get_index_cached",
                        return_value=_fake_index(),
                    ),
                    patch("agent_foundry.loop.complete_chain", side_effect=fake_complete),
                ):
                    barrier.wait(timeout=5)
                    results.append(resume_loop(req, cfg=cfg, db_path=db))

            threads = [threading.Thread(target=worker) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=15)

            self.assertEqual(len(calls), 1)
            successes = [r for r in results if r.success]
            conflicts = [r for r in results if r.failure_kind == "session_conflict"]
            self.assertEqual(len(successes), 1)
            self.assertEqual(len(conflicts), 1)
            session = get_loop_session(db, sid)
            self.assertEqual(session["revision"], 1)
            self.assertEqual(session["turns"], 1)


if __name__ == "__main__":
    unittest.main()
