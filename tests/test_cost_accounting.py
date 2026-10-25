"""T19/T20: every attempt is metered, costs carry provenance, budgets stop calls."""

import dataclasses
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_foundry.config import Config
from agent_foundry.executor import (
    accounting_for,
    complete_chain,
    execute,
    summarize_calls,
)
from agent_foundry.logging_db import get_execution_accounting
from agent_foundry.models import CallRecord, ExecuteRequest, LoopRequest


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


def _loop_cfg(tmp: str) -> Config:
    cfg = Config.load(Path(tmp) / "missing.toml")
    return dataclasses.replace(
        cfg,
        core=dataclasses.replace(cfg.core, spill_enabled=False, policy_mode="off"),
    )


class CallMeterTests(unittest.TestCase):
    def test_failed_fallback_is_recorded_once_per_attempt(self):
        calls: list[CallRecord] = []

        def fake(messages, *, model, **kwargs):
            if model == "primary-model":
                raise ValueError("boom")
            return ("ok", 10, 0.5, {"prompt_tokens": 6, "completion_tokens": 4})

        with patch("agent_foundry.executor.complete", side_effect=fake):
            text, _tokens, _cost, used, _attempts, _usage = complete_chain(
                [{"role": "user", "content": "hi"}],
                models=["primary-model", "fallback-model"],
                calls=calls,
            )
        self.assertEqual(text, "ok")
        self.assertEqual(used, "fallback-model")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].role, "primary")
        self.assertEqual(calls[0].status, "error")
        self.assertEqual(calls[1].role, "fallback")
        self.assertEqual(calls[1].status, "ok")
        self.assertEqual(calls[1].prompt_tokens, 6)
        self.assertEqual(calls[1].completion_tokens, 4)
        self.assertEqual(calls[1].cost_status, "reported")

    def test_missing_usage_is_not_reported_and_not_free(self):
        calls: list[CallRecord] = []
        with patch("agent_foundry.executor.complete", return_value=("ok", 10, 0.005)):
            complete_chain([{"role": "user", "content": "hi"}], models=["m"], calls=calls)
        # A cost without usage is a price-derived estimate, never "reported".
        self.assertEqual(calls[0].cost_status, "estimated")
        total, status = accounting_for(calls, 0.0, {})
        self.assertAlmostEqual(total, 0.005)
        self.assertEqual(status, "estimated")

    def test_no_usage_and_no_cost_is_unknown(self):
        calls: list[CallRecord] = []
        with patch("agent_foundry.executor.complete", return_value=("ok", 0, 0.0)):
            complete_chain([{"role": "user", "content": "hi"}], models=["m"], calls=calls)
        self.assertEqual(calls[0].cost_status, "unknown")
        total, status = accounting_for(calls, 0.0, {})
        self.assertEqual(total, 0.0)
        self.assertEqual(status, "unknown")

    def test_aggregate_stays_conservative_across_provenance(self):
        reported = CallRecord(cost_usd=0.2, cost_status="reported")
        unknown = CallRecord(cost_usd=0.0, cost_status="unknown")
        self.assertEqual(summarize_calls([reported])["cost_status"], "reported")
        self.assertEqual(summarize_calls([reported, unknown])["cost_status"], "unknown")
        self.assertAlmostEqual(summarize_calls([reported, unknown])["cost_usd"], 0.2)


class ExecuteAccountingTests(unittest.TestCase):
    def test_success_persists_cost_status_and_call_records(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            with patch(
                "agent_foundry.executor.complete",
                return_value=(
                    "answer",
                    10,
                    0.25,
                    {"prompt_tokens": 6, "completion_tokens": 4},
                ),
            ):
                resp = execute(
                    ExecuteRequest(skill_id="generic-reasoning", prompt="hi"),
                    model="test-model",
                    skill_paths={},
                    db_path=db,
                )
            self.assertTrue(resp.success)
            self.assertEqual(resp.cost_status, "reported")
            self.assertAlmostEqual(resp.cost_usd, 0.25)

            conn = sqlite3.connect(db)
            try:
                row = conn.execute("SELECT id, cost_status, calls_json FROM executions").fetchone()
            finally:
                conn.close()
            self.assertEqual(row[1], "reported")
            accounting = get_execution_accounting(db, row[0])
            self.assertEqual(accounting["cost_status"], "reported")
            self.assertEqual(len(accounting["calls"]), 1)
            self.assertEqual(accounting["calls"][0]["prompt_tokens"], 6)
            self.assertEqual(accounting["calls"][0]["status"], "ok")

    def test_missing_usage_is_estimated_not_reported(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            with patch("agent_foundry.executor.complete", return_value=("answer", 10, 0.005)):
                resp = execute(
                    ExecuteRequest(skill_id="generic-reasoning", prompt="hi"),
                    model="test-model",
                    skill_paths={},
                    db_path=db,
                )
            self.assertEqual(resp.cost_status, "estimated")
            self.assertAlmostEqual(resp.cost_usd, 0.005)

    def test_per_call_budget_blocks_before_dispatch(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            with patch("agent_foundry.executor.complete") as complete:
                resp = execute(
                    ExecuteRequest(skill_id="generic-reasoning", prompt="hi"),
                    model="test-model",
                    skill_paths={},
                    db_path=db,
                    max_tokens=50,
                    options={"per_call_token_budget": 1},
                )
            complete.assert_not_called()
            self.assertEqual(resp.failure_kind, "budget")
            self.assertEqual(resp.tokens_used, 0)
            self.assertEqual(resp.cost_status, "unknown")
            conn = sqlite3.connect(db)
            try:
                row = conn.execute("SELECT failure_kind, cost_status FROM executions").fetchone()
            finally:
                conn.close()
            self.assertEqual(row, ("budget", "unknown"))


class PersistContentTests(unittest.TestCase):
    def test_opt_out_stores_metadata_only_and_no_spill(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            spill = Path(d) / "spill"
            with patch(
                "agent_foundry.executor.complete",
                return_value=(
                    "0123456789",
                    10,
                    0.1,
                    {"prompt_tokens": 6, "completion_tokens": 4},
                ),
            ):
                resp = execute(
                    ExecuteRequest(skill_id="generic-reasoning", prompt="secret"),
                    model="test-model",
                    skill_paths={},
                    db_path=db,
                    options={
                        "persist_content": False,
                        "spill_enabled": True,
                        "spill_root": str(spill),
                        "output_preview_chars": 5,
                    },
                )
            self.assertTrue(resp.success)
            self.assertEqual(resp.output, "01234")
            self.assertIsNone(resp.output_ref)
            self.assertFalse(resp.full_output_available)
            self.assertFalse(spill.exists())
            conn = sqlite3.connect(db)
            try:
                row = conn.execute("SELECT prompt, output, output_ref FROM executions").fetchone()
            finally:
                conn.close()
            self.assertEqual(row, ("", "", None))


class LoopAccountingTests(unittest.TestCase):
    def test_loop_persists_actual_cost_and_model(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            cfg = _loop_cfg(d)
            with (
                patch("agent_foundry.loop.get_index_cached") as get_index,
                patch("agent_foundry.loop._pick_skill") as pick,
                patch(
                    "agent_foundry.loop.complete_chain",
                    return_value=("answer", 5, 0.001, "used-model", 1, {}),
                ),
                patch("agent_foundry.logging_db.create_loop_session", return_value=1),
                patch("agent_foundry.logging_db.claim_loop_session", return_value=True),
                patch("agent_foundry.logging_db.start_attempt", return_value=None),
            ):
                get_index.return_value = _fake_index()
                pick.return_value = ("generic-reasoning", [], None)
                from agent_foundry.loop import run_loop

                resp = run_loop(LoopRequest(prompt="hi"), cfg=cfg, db_path=db)
            self.assertTrue(resp.success)
            self.assertEqual(resp.model, "used-model")
            self.assertAlmostEqual(resp.cost_usd, 0.001)
            self.assertEqual(resp.cost_status, "estimated")
            conn = sqlite3.connect(db)
            try:
                row = conn.execute("SELECT cost_usd, model, cost_status FROM executions").fetchone()
            finally:
                conn.close()
            self.assertAlmostEqual(row[0], 0.001)
            self.assertEqual(row[1], "used-model")
            self.assertEqual(row[2], "estimated")


if __name__ == "__main__":
    unittest.main()
