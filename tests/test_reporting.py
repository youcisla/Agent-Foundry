"""N12: actual-spend reporting from calls_json with honest unknown costs."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner

from agent_foundry.cli import cli
from agent_foundry.logging_db import init_db
from agent_foundry.reporting import (
    actual_spend_report,
    normalize_since,
    reliability_distributions,
)

_T = "2026-10-01T10:00:00+00:00"
_T2 = "2026-10-02T11:00:00+00:00"


def _calls(*, status: str, cost: float, tokens: int = 10) -> str:
    return json.dumps(
        [
            {
                "role": "primary",
                "model": "fake-model",
                "prompt_tokens": tokens,
                "completion_tokens": 1,
                "cost_usd": cost,
                "cost_status": status,
                "status": "ok",
            }
        ]
    )


def _seed(db: Path) -> None:
    init_db(db)
    rows = [
        (
            _T,
            "api-design",
            "",
            50,
            1.0,
            1,
            0.25,
            "model-a",
            None,
            None,
            "reported",
            _calls(status="reported", cost=0.25),
        ),
        (
            _T2,
            "skill-index",
            "",
            30,
            0.5,
            0,
            0.005,
            "model-b",
            "provider",
            "ok",
            "estimated",
            _calls(status="estimated", cost=0.005, tokens=20),
        ),
        (
            _T2,
            "api-design",
            "",
            10,
            0.2,
            1,
            0.0,
            None,
            None,
            "unknown",
            "unknown",
            None,
        ),
    ]
    conn = sqlite3.connect(db)
    try:
        conn.executemany(
            """INSERT INTO executions
               (timestamp, skill_id, prompt, tokens_used, duration_seconds,
                success, cost_usd, model, failure_kind, judge_status,
                cost_status, calls_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )
        conn.commit()
    finally:
        conn.close()


class ActualSpendTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "executions.db"

    def test_totals_split_known_and_unknown_cost(self):
        _seed(self.db)
        report = actual_spend_report(self.db)
        totals = report["totals"]
        self.assertEqual(totals["executions"], 3)
        self.assertEqual(totals["successes"], 2)
        self.assertEqual(totals["failures"], 1)
        self.assertAlmostEqual(totals["known_cost_usd"], 0.255)
        self.assertEqual(totals["unknown_cost_executions"], 1)
        self.assertEqual(
            totals["cost_status_counts"],
            {"reported": 1, "estimated": 1, "unknown": 1},
        )
        self.assertEqual(totals["calls"], 2)
        self.assertEqual(totals["unknown_cost_calls"], 0)
        self.assertEqual(report["reliability"]["failure_kind_counts"]["provider"], 1)
        self.assertEqual(report["reliability"]["judge_status_counts"]["ok"], 1)

    def test_known_cost_equals_sum_of_call_costs(self):
        _seed(self.db)
        report = actual_spend_report(self.db)
        by_model = {entry["model"]: entry for entry in report["by_model"]}
        self.assertAlmostEqual(by_model["model-a"]["known_cost_usd"], 0.25)
        self.assertAlmostEqual(by_model["model-b"]["known_cost_usd"], 0.005)
        self.assertEqual(by_model["(unrecorded)"]["unknown_cost_executions"], 1)

    def test_groups_by_skill_and_day(self):
        _seed(self.db)
        report = actual_spend_report(self.db)
        by_skill = {entry["skill_id"]: entry for entry in report["by_skill"]}
        self.assertEqual(by_skill["api-design"]["executions"], 2)
        self.assertEqual(by_skill["api-design"]["unknown_cost_executions"], 1)
        days = [entry["day"] for entry in report["by_day"]]
        self.assertEqual(days, ["2026-10-01", "2026-10-02"])

    def test_since_and_skill_filters(self):
        _seed(self.db)
        since = actual_spend_report(self.db, since="2026-10-02")
        self.assertEqual(since["totals"]["executions"], 2)
        self.assertEqual(since["since"], "2026-10-02T00:00:00+00:00")
        filtered = actual_spend_report(self.db, skill_id="api-design")
        self.assertEqual(filtered["totals"]["executions"], 2)
        self.assertEqual(filtered["skill"], "api-design")

    def test_missing_database_is_reported_not_created(self):
        report = actual_spend_report(self.db)
        self.assertFalse(report["db_exists"])
        self.assertFalse(report["db_readable"])
        self.assertEqual(report["totals"]["executions"], 0)
        self.assertFalse(self.db.exists())

    def test_report_is_json_serializable_and_versioned(self):
        _seed(self.db)
        report = actual_spend_report(self.db)
        self.assertEqual(report["report_version"], 1)
        json.dumps(report)

    def test_legacy_rows_without_provenance_are_unknown(self):
        conn = sqlite3.connect(self.db)
        try:
            conn.execute(
                """CREATE TABLE executions (
                       id INTEGER PRIMARY KEY AUTOINCREMENT,
                       timestamp DATETIME NOT NULL,
                       skill_id TEXT NOT NULL,
                       prompt TEXT NOT NULL,
                       tokens_used INTEGER NOT NULL DEFAULT 0,
                       duration_seconds REAL NOT NULL DEFAULT 0,
                       success INTEGER NOT NULL DEFAULT 0,
                       cost_usd REAL NOT NULL DEFAULT 0,
                       model TEXT)"""
            )
            conn.execute(
                """INSERT INTO executions
                   (timestamp, skill_id, prompt, tokens_used, duration_seconds,
                    success, cost_usd, model)
                   VALUES (?, ?, '', 5, 0.1, 1, 0.0, 'legacy-model')""",
                (_T, "legacy-skill"),
            )
            conn.commit()
        finally:
            conn.close()
        report = actual_spend_report(self.db)
        self.assertTrue(report["db_readable"])
        self.assertEqual(report["totals"]["unknown_cost_executions"], 1)
        self.assertEqual(report["totals"]["known_cost_usd"], 0.0)

    def test_normalize_since_accepts_date_and_datetime(self):
        self.assertEqual(normalize_since("2026-10-02"), "2026-10-02T00:00:00+00:00")
        self.assertEqual(normalize_since("2026-10-02T12:30:00Z"), "2026-10-02T12:30:00+00:00")
        self.assertIsNone(normalize_since(None))
        with self.assertRaises(ValueError):
            normalize_since("not-a-date")

    def test_reliability_distributions_are_compact(self):
        _seed(self.db)
        distributions = reliability_distributions(self.db)
        self.assertEqual(distributions["cost_status"]["unknown"], 1)
        self.assertEqual(distributions["attempts"], 3)
        self.assertEqual(distributions["unknown_cost_executions"], 1)


class CostReportCliTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "executions.db"
        _seed(self.db)
        self.patch = patch("agent_foundry.config.LOG_DB_PATH", self.db)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_actual_json_outputs_the_report(self):
        result = CliRunner().invoke(cli, ["cost-report", "--actual", "--json"])
        self.assertEqual(result.exit_code, 0, result.output)
        report = json.loads(result.output)
        self.assertEqual(report["report_version"], 1)
        self.assertEqual(report["totals"]["unknown_cost_executions"], 1)
        self.assertAlmostEqual(report["totals"]["known_cost_usd"], 0.255)

    def test_actual_table_never_renders_unknown_as_zero_dollars(self):
        result = CliRunner().invoke(cli, ["cost-report", "--actual"])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("unknown cost: 1 execution", result.output)
        self.assertIn("$0.255000", result.output)

    def test_actual_filters_and_bad_since(self):
        result = CliRunner().invoke(
            cli, ["cost-report", "--actual", "--skill", "api-design", "--json"]
        )
        self.assertEqual(result.exit_code, 0, result.output)
        report = json.loads(result.output)
        self.assertEqual(report["totals"]["executions"], 2)
        bad = CliRunner().invoke(cli, ["cost-report", "--actual", "--since", "nope"])
        self.assertEqual(bad.exit_code, 2)

    def test_actual_mode_needs_no_index(self):
        result = CliRunner().invoke(
            cli, ["cost-report", "--actual", "--json", "--since", "2026-10-02"]
        )
        self.assertEqual(result.exit_code, 0, result.output)
        report = json.loads(result.output)
        self.assertEqual(report["totals"]["executions"], 2)

    def test_status_json_has_distributions(self):
        result = CliRunner().invoke(cli, ["status", "--json"])
        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.output)
        self.assertIn("stats", payload)
        self.assertEqual(payload["distributions"]["cost_status"]["unknown"], 1)
        self.assertEqual(payload["distributions"]["attempts"], 3)
        self.assertIn("content", payload)


if __name__ == "__main__":
    unittest.main()
