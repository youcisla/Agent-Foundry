"""N09: request identity bounds duplicate local provider dispatch.

These tests drive the offline provider stub only. They prove local
at-most-one dispatch; they make no claim about provider-side billing.
"""

from __future__ import annotations

import dataclasses
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_foundry.config import Config
from agent_foundry.executor import execute
from agent_foundry.indexer import build_index, write_index
from agent_foundry.invocation import (
    InvocationPolicy,
    build_invocation,
    request_digest,
)
from agent_foundry.logging_db import claim_request, get_request
from agent_foundry.models import ExecuteRequest, LoopRequest

ROOT = Path(__file__).resolve().parent.parent


def _cfg(tmp: Path, **core_changes) -> Config:
    index_path = tmp / "index.json"
    write_index(build_index(ROOT / "skills"), index_path)
    base = Config()
    core_changes.setdefault("skills_dir", str(ROOT / "skills"))
    core = dataclasses.replace(base.core, index_path=str(index_path), **core_changes)
    return dataclasses.replace(base, core=core)


def _req(**kwargs) -> ExecuteRequest:
    payload = {"skill_id": "generic-reasoning", "prompt": "hello"}
    payload.update(kwargs)
    return ExecuteRequest(**payload)


class ExecuteIdempotencyTests(unittest.TestCase):
    def test_concurrent_same_id_dispatches_once(self):
        started = threading.Event()
        release = threading.Event()
        calls: list = []

        def recorder(messages, **kwargs):
            calls.append(kwargs)
            started.set()
            release.wait(10)
            return ("answer", 5, 0.0)

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            cfg = _cfg(tmp)
            db = tmp / "log.db"
            failures: list = []

            def first() -> None:
                try:
                    execute(
                        _req(request_id="req-1"),
                        model=cfg.core.default_llm,
                        skill_paths={},
                        db_path=db,
                    )
                except Exception as exc:  # pragma: no cover - surfaced below
                    failures.append(exc)

            with patch("agent_foundry.executor.complete", side_effect=recorder):
                worker = threading.Thread(target=first)
                worker.start()
                self.assertTrue(started.wait(10), "first dispatch never started")
                second = execute(
                    _req(request_id="req-1"),
                    model=cfg.core.default_llm,
                    skill_paths={},
                    db_path=db,
                )
                release.set()
                worker.join(10)
            self.assertEqual(failures, [])
            self.assertEqual(len(calls), 1)
            self.assertFalse(second.success)
            self.assertEqual(second.failure_kind, "request_incomplete")

            # A later retry returns the stored outcome without a new dispatch.
            with patch("agent_foundry.executor.complete", side_effect=recorder):
                replay = execute(
                    _req(request_id="req-1"),
                    model=cfg.core.default_llm,
                    skill_paths={},
                    db_path=db,
                )
            self.assertEqual(len(calls), 1)
            self.assertTrue(replay.success)
            self.assertEqual(replay.output, "answer")

    def test_changed_payload_conflicts_without_dispatch(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            cfg = _cfg(tmp)
            db = tmp / "log.db"
            with patch(
                "agent_foundry.executor.complete", return_value=("answer", 5, 0.0)
            ) as complete:
                execute(
                    _req(request_id="req-2"),
                    model=cfg.core.default_llm,
                    skill_paths={},
                    db_path=db,
                )
                conflict = execute(
                    _req(request_id="req-2", prompt="different work"),
                    model=cfg.core.default_llm,
                    skill_paths={},
                    db_path=db,
                )
            self.assertEqual(complete.call_count, 1)
            self.assertFalse(conflict.success)
            self.assertEqual(conflict.failure_kind, "request_conflict")
            self.assertIn("different payload", conflict.error or "")

    def test_distinct_ids_both_run(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            cfg = _cfg(tmp)
            db = tmp / "log.db"
            with patch(
                "agent_foundry.executor.complete", return_value=("answer", 5, 0.0)
            ) as complete:
                first = execute(
                    _req(request_id="a"),
                    model=cfg.core.default_llm,
                    skill_paths={},
                    db_path=db,
                )
                second = execute(
                    _req(request_id="b"),
                    model=cfg.core.default_llm,
                    skill_paths={},
                    db_path=db,
                )
            self.assertEqual(complete.call_count, 2)
            self.assertTrue(first.success)
            self.assertTrue(second.success)

    def test_restart_uncertainty_is_visible_and_not_redispatched(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            cfg = _cfg(tmp)
            db = tmp / "log.db"
            request = _req(request_id="req-stale")
            # execute() resolves legacy keyword arguments; replicate that exact
            # policy so the stored digest matches the retry.
            policy = InvocationPolicy.from_legacy(
                model_chain=[cfg.core.default_llm],
                fallback_prompt=None,
                timeout_seconds=120,
                max_tokens=0,
                retries=2,
                policy_mode="off",
                project_id=None,
                attest_manifest=None,
                attest_key_path=None,
                attest_strict=False,
                options=None,
            )
            claim_request(
                db,
                request_id="req-stale",
                project_id="",
                payload_digest=request_digest(request, policy),
            )
            # Simulate a process that claimed the id and died: the row stays
            # running and its timestamp becomes stale.
            conn = sqlite3.connect(db)
            try:
                conn.execute("UPDATE request_keys SET updated = '2000-01-01T00:00:00+00:00'")
                conn.commit()
            finally:
                conn.close()
            with patch("agent_foundry.executor.complete") as complete:
                resp = execute(
                    request,
                    model=cfg.core.default_llm,
                    skill_paths={},
                    db_path=db,
                )
            complete.assert_not_called()
            self.assertFalse(resp.success)
            self.assertEqual(resp.failure_kind, "request_incomplete")
            self.assertIn("uncertain", resp.error or "")

    def test_retention_off_replay_reports_result_unavailable(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            cfg = _cfg(tmp)
            db = tmp / "log.db"
            request = _req(request_id="req-retained")
            policy = build_invocation(cfg, request)
            policy = dataclasses.replace(policy, persist_content=False)
            with patch(
                "agent_foundry.executor.complete", return_value=("secret body", 5, 0.0)
            ) as complete:
                first = execute(
                    request,
                    model=policy.primary_model,
                    skill_paths={},
                    db_path=db,
                    policy=policy,
                )
                replay = execute(
                    request,
                    model=policy.primary_model,
                    skill_paths={},
                    db_path=db,
                    policy=policy,
                )
            self.assertEqual(complete.call_count, 1)
            self.assertTrue(first.success)
            self.assertFalse(replay.success)
            self.assertEqual(replay.failure_kind, "request_incomplete")
            self.assertIn("not retained", replay.error or "")


class LoopIdempotencyTests(unittest.TestCase):
    def test_repeated_loop_id_replays_without_second_dispatch(self):
        from agent_foundry.loop import run_loop

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            cfg = _cfg(tmp)
            db = tmp / "log.db"
            with patch(
                "agent_foundry.executor.complete", return_value=("loop answer", 5, 0.0)
            ) as complete:
                first = run_loop(
                    LoopRequest(prompt="hello", request_id="loop-1"),
                    cfg=cfg,
                    db_path=db,
                )
                second = run_loop(
                    LoopRequest(prompt="hello", request_id="loop-1"),
                    cfg=cfg,
                    db_path=db,
                )
            self.assertEqual(complete.call_count, 1)
            self.assertTrue(first.success)
            self.assertTrue(second.success)
            self.assertEqual(second.output, first.output)
            rows = get_request(db, request_id="loop-1", project_id="")
            self.assertIsNotNone(rows)
            self.assertEqual(rows["state"], "completed")


if __name__ == "__main__":
    unittest.main()
