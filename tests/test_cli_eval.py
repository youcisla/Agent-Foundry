"""N19 CLI wiring: eval renders the honest shape and forwards harness flags."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner

from agent_foundry.cli import cli

ARTIFACT = str(Path("data") / "evals" / "run-1.json")

RESULT = {
    "run_id": "run-1",
    "status": "insufficient_evidence",
    "insufficient_evidence": True,
    "reasons": ["sample_below_minimum"],
    "scored": 1,
    "with_skill_pass_rate": None,
    "no_skill_pass_rate": None,
    "skill_lift": None,
    "counters": {
        "with_skill": {
            "pass": 0,
            "fail": 0,
            "unscored": 1,
            "provider_failure": 0,
        },
        "no_skill": {
            "pass": 0,
            "fail": 0,
            "unscored": 1,
            "provider_failure": 0,
        },
    },
    "pairs": {
        "both_pass": 0,
        "both_fail": 0,
        "with_only": 0,
        "without_only": 0,
    },
    "cost": {"cost_status": "unknown", "total_usd": 0.0},
    "total_cost_usd": 0.0,
    "settings": {},
    "artifact_path": ARTIFACT,
    "tasks": [
        {
            "id": "t1",
            "with_skill": {"state": "unscored"},
            "no_skill": {"state": "unscored"},
            "order": ["with_skill", "no_skill"],
            "with_skill_pass": None,
            "no_skill_pass": None,
        }
    ],
}


def _tasks_file(tmp: Path) -> Path:
    path = tmp / "tasks.json"
    path.write_text("[]", encoding="utf-8")
    return path


class EvalCliTests(unittest.TestCase):
    def test_human_output_shows_evidence_fields_and_artifact(self):
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            tasks = _tasks_file(Path(d))
            with patch("agent_foundry.eval.run_eval", return_value=RESULT):
                result = CliRunner().invoke(cli, ["eval", "--tasks", str(tasks)])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("evidence: insufficient_evidence", result.output)
        self.assertIn("sample_below_minimum", result.output)
        self.assertIn("with_skill: total=1", result.output)
        self.assertIn("provider_failure=0", result.output)
        self.assertIn("both_pass=0", result.output)
        self.assertIn("not reported", result.output)
        self.assertIn(ARTIFACT, result.output)
        self.assertIn("gitignored", result.output)

    def test_json_output_is_machine_readable(self):
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            tasks = _tasks_file(Path(d))
            with patch("agent_foundry.eval.run_eval", return_value=RESULT):
                result = CliRunner().invoke(cli, ["eval", "--tasks", str(tasks), "--json"])
        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.output)
        self.assertEqual(payload["status"], "insufficient_evidence")
        self.assertIsNone(payload["skill_lift"])

    def test_require_valid_exits_nonzero_on_insufficient_evidence(self):
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            tasks = _tasks_file(Path(d))
            with patch("agent_foundry.eval.run_eval", return_value=RESULT):
                result = CliRunner().invoke(
                    cli,
                    ["eval", "--tasks", str(tasks), "--json", "--require-valid"],
                )
        self.assertEqual(result.exit_code, 1)

    def test_harness_flags_are_forwarded(self):
        import tempfile

        captured: dict = {}

        def fake_run_eval(tasks_path, **kwargs):
            captured["tasks_path"] = tasks_path
            captured.update(kwargs)
            return RESULT

        with tempfile.TemporaryDirectory() as d:
            tasks = _tasks_file(Path(d))
            with patch("agent_foundry.eval.run_eval", side_effect=fake_run_eval):
                result = CliRunner().invoke(
                    cli,
                    [
                        "eval",
                        "--tasks",
                        str(tasks),
                        "--min-paired-sample",
                        "2",
                        "--artifact-dir",
                        str(Path(d) / "artifacts"),
                        "--seed",
                        "7",
                        "--temperature",
                        "0.2",
                        "--policy-mode",
                        "enforce",
                        "--no-artifact",
                    ],
                )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(captured["min_paired_sample"], 2)
        self.assertEqual(captured["seed"], 7)
        self.assertAlmostEqual(captured["temperature"], 0.2)
        self.assertEqual(captured["artifact_dir"], Path(d) / "artifacts")
        self.assertFalse(captured["write_artifact"])
        self.assertEqual(captured["cfg"].core.policy_mode, "enforce")


if __name__ == "__main__":
    unittest.main()
