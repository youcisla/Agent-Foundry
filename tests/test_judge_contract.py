"""T11: judge rubric loading and typed 0-10 score contract."""
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agent_foundry import judge


def _response(payload) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(
            message=SimpleNamespace(content=json.dumps(payload)))]
    )


class JudgeContractTests(unittest.TestCase):
    def test_rubric_ships_and_is_loaded(self):
        text = judge.load_rubric()
        self.assertIn("correctness", text)
        self.assertIn(judge.RUBRIC_VERSION, text)

    def test_valid_scores_derive_quality(self):
        payload = {"correctness": 9, "slop": 1, "scope": 8, "verdict": "pass"}
        with patch("litellm.completion", return_value=_response(payload)):
            result = judge.judge_output("task", "output", model="m")
        self.assertEqual(result.status, "ok")
        self.assertAlmostEqual(result.quality, 0.8)
        self.assertEqual(result.verdict, "pass")
        self.assertEqual(result.scores["rubric_version"], judge.RUBRIC_VERSION)

    def test_empty_object_is_not_a_score(self):
        with patch("litellm.completion", return_value=_response({})):
            result = judge.judge_output("task", "output", model="m")
        self.assertEqual(result.status, "unparseable")
        self.assertIsNone(result.scores)

    def test_out_of_range_and_non_finite_rejected(self):
        for payload in (
            {"correctness": 11, "slop": 1, "scope": 8},
            {"correctness": -1, "slop": 1, "scope": 8},
            {"correctness": "9", "slop": 1, "scope": 8},
            {"correctness": True, "slop": 1, "scope": 8},
        ):
            with patch("litellm.completion", return_value=_response(payload)):
                result = judge.judge_output("task", "output", model="m")
            self.assertEqual(result.status, "unparseable", payload)

    def test_slop_lowers_quality(self):
        payload = {"correctness": 9, "slop": 5, "scope": 9, "verdict": "revise"}
        with patch("litellm.completion", return_value=_response(payload)):
            result = judge.judge_output("task", "output", model="m")
        self.assertAlmostEqual(result.quality, 0.5)
        self.assertEqual(result.verdict, "revise")

    def test_low_quality_rejects(self):
        payload = {"correctness": 3, "slop": 1, "scope": 3, "verdict": "reject"}
        with patch("litellm.completion", return_value=_response(payload)):
            result = judge.judge_output("task", "output", model="m")
        self.assertEqual(result.verdict, "reject")

    def test_model_verdict_mismatch_is_flagged_not_trusted(self):
        payload = {"correctness": 9, "slop": 9, "scope": 9, "verdict": "pass"}
        with patch("litellm.completion", return_value=_response(payload)):
            result = judge.judge_output("task", "output", model="m")
        self.assertEqual(result.verdict, "reject")
        self.assertTrue(result.scores["verdict_mismatch"])

    def test_missing_rubric_fails_visibly(self):
        with patch.object(judge, "RUBRIC_PATH", Path("does-not-exist.md")):
            result = judge.judge_output("task", "output", model="m")
        self.assertEqual(result.status, "rubric_missing")
        self.assertIsNone(result.scores)


if __name__ == "__main__":
    unittest.main()
