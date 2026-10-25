"""Tests for the offline routing evaluation (N15).

The corpus is original work. These tests are offline: they build the real
index from the repository and exercise the lexical ranking path only.
"""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "foundry-route-eval.py"
SPEC = importlib.util.spec_from_file_location("foundry_route_eval", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


def run_cli(*args: str, timeout: int = 180) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("PYTHONPATH", str(ROOT))
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        check=False,
    )


class RoutingCorpusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = MODULE.build_index(MODULE.DEFAULT_SKILLS)
        cls.cases = MODULE.load_prompts(MODULE.DEFAULT_PROMPTS)
        cls.errors, cls.stats = MODULE.validate_corpus(cls.cases, cls.index)
        cls.skills = MODULE.skill_ids(cls.index)

    def test_corpus_schema_is_valid(self):
        self.assertEqual(self.errors, [])

    def test_corpus_coverage_and_holdout(self):
        self.assertGreaterEqual(self.stats["cases"], 100)
        self.assertEqual(self.stats["skills_covered"], len(self.skills))
        core = [sid for sid, meta in self.skills.items() if meta["category"] == "core"]
        self.assertEqual(self.stats["core_skills_covered"], len(core))
        fraction = self.stats["holdout_fraction"]
        self.assertGreaterEqual(fraction, 0.25)
        self.assertLessEqual(fraction, 0.30)

    def test_every_core_skill_has_two_cases(self):
        counts: dict[str, int] = {}
        for case in self.cases:
            counts[case["expected_skill"]] = counts.get(case["expected_skill"], 0) + 1
        core = [sid for sid, meta in self.skills.items() if meta["category"] == "core"]
        for skill_id in core:
            self.assertGreaterEqual(
                counts.get(skill_id, 0), 2, f"core skill {skill_id} needs 2 cases"
            )

    def test_prompts_are_original_strings(self):
        import re

        url = re.compile(r"https?://", re.IGNORECASE)
        for case in self.cases:
            self.assertTrue(case["prompt"].strip())
            self.assertTrue(case["notes"].strip())
            self.assertIsNone(url.search(case["prompt"]))


class RoutingMetricTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = MODULE.build_index(MODULE.DEFAULT_SKILLS)
        cls.cases = MODULE.load_prompts(MODULE.DEFAULT_PROMPTS)
        cls.cfg = MODULE.PlannerConfig(semantic_enabled=False, rerank_enabled=False)
        cls.result = MODULE.evaluate(cls.cases, cls.index, cls.cfg)
        cls.digest = MODULE.corpus_digest(MODULE.DEFAULT_PROMPTS)
        cls.result["corpus"] = {"sha256": cls.digest}

    def test_metrics_are_deterministic(self):
        again = MODULE.evaluate(self.cases, self.index, self.cfg)
        self.assertEqual(again["metrics"], self.result["metrics"])
        self.assertEqual(again["per_skill"], self.result["per_skill"])

    def test_committed_baseline_passes_the_gate(self):
        baseline = json.loads(MODULE.DEFAULT_BASELINE.read_text(encoding="utf-8"))
        thresholds = MODULE.load_thresholds(MODULE.DEFAULT_THRESHOLDS)
        self.assertEqual(MODULE.gate_check(self.result, baseline, thresholds), [])

    def test_baseline_matches_current_metrics(self):
        baseline = json.loads(MODULE.DEFAULT_BASELINE.read_text(encoding="utf-8"))
        for split in MODULE.SPLITS:
            for key in ("cases", "top1", "top3", "top3_strict", "mrr"):
                self.assertEqual(
                    baseline["metrics"][split][key],
                    self.result["metrics"][split][key],
                    f"baseline {split}.{key} is stale; re-run --update-baseline",
                )
        self.assertEqual(baseline["corpus"]["sha256"], self.digest)

    def test_gate_detects_regression(self):
        thresholds = MODULE.default_thresholds()
        baseline = {
            "corpus": {"sha256": self.digest},
            "metrics": {
                split: {
                    "top1_rate": self.result["metrics"][split]["top1_rate"] + 0.1,
                    "top3_rate": self.result["metrics"][split]["top3_rate"] + 0.1,
                    "mrr": self.result["metrics"][split]["mrr"] + 0.1,
                }
                for split in MODULE.SPLITS
            },
            "per_skill": {},
        }
        failures = MODULE.gate_check(self.result, baseline, thresholds)
        self.assertTrue(any("regressed" in failure for failure in failures))
        self.assertTrue(any("top1_rate" in failure for failure in failures))

    def test_gate_detects_per_skill_floor_drop(self):
        thresholds = MODULE.default_thresholds()
        per_skill = {
            skill_id: {"cases": row["cases"], "top1": row["top1"]}
            for skill_id, row in self.result["per_skill"].items()
        }
        victim = next(skill_id for skill_id, row in per_skill.items() if row["cases"] >= 2)
        # Inflate the baseline by three top-1 hits: more than the allowed drop.
        per_skill[victim] = {
            "cases": per_skill[victim]["cases"] + 3,
            "top1": per_skill[victim]["top1"] + 3,
        }
        baseline = {
            "corpus": {"sha256": self.digest},
            "metrics": self.result["metrics"],
            "per_skill": per_skill,
        }
        failures = MODULE.gate_check(self.result, baseline, thresholds)
        self.assertTrue(
            any("per-skill floor" in failure and victim in failure for failure in failures)
        )

    def test_gate_detects_corpus_hash_change(self):
        thresholds = MODULE.default_thresholds()
        baseline = {
            "corpus": {"sha256": "0" * 64},
            "metrics": self.result["metrics"],
            "per_skill": {},
        }
        failures = MODULE.gate_check(self.result, baseline, thresholds)
        self.assertTrue(any("corpus changed" in failure for failure in failures))

    def test_gate_allows_improvement(self):
        thresholds = MODULE.default_thresholds()
        baseline = {
            "corpus": {"sha256": self.digest},
            "metrics": {
                split: {
                    "top1_rate": max(0.0, self.result["metrics"][split]["top1_rate"] - 0.2),
                    "top3_rate": max(0.0, self.result["metrics"][split]["top3_rate"] - 0.2),
                    "mrr": max(0.0, self.result["metrics"][split]["mrr"] - 0.2),
                }
                for split in MODULE.SPLITS
            },
            "per_skill": {},
        }
        self.assertEqual(MODULE.gate_check(self.result, baseline, thresholds), [])


class RoutingCliTests(unittest.TestCase):
    def test_check_mode_passes_end_to_end(self):
        proc = run_cli("--check")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("GATE PASSED", proc.stdout)

    def test_json_mode_is_deterministic(self):
        first = run_cli("--json")
        second = run_cli("--json")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(first.stdout, second.stdout)
        payload = json.loads(first.stdout)
        self.assertEqual(payload["corpus"]["skills_covered"], 41)
        self.assertIn("all", payload["metrics"])
        self.assertIn("holdout", payload["metrics"])

    def test_check_mode_fails_on_inflated_baseline(self):
        baseline = json.loads(MODULE.DEFAULT_BASELINE.read_text(encoding="utf-8"))
        for split in MODULE.SPLITS:
            baseline["metrics"][split]["top1_rate"] = min(
                1.0, baseline["metrics"][split]["top1_rate"] + 0.1
            )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "baseline.json"
            path.write_text(json.dumps(baseline), encoding="utf-8")
            proc = run_cli("--check", "--baseline", str(path))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("GATE FAILED", proc.stdout)
        self.assertIn("regressed", proc.stdout)

    def test_invalid_corpus_exits_two(self):
        with tempfile.TemporaryDirectory() as tmp:
            corpus = Path(tmp) / "prompts.jsonl"
            corpus.write_text(
                json.dumps(
                    {
                        "id": "bad-case",
                        "prompt": "too short",
                        "expected_skill": "does-not-exist",
                        "acceptable_top3": [],
                        "hard_negatives": [],
                        "split": "dev",
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            proc = run_cli("--prompts", str(corpus))
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("corpus validation failed", proc.stderr)
