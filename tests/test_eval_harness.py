"""N19: honest paired efficacy harness.

Offline fake-provider only. Tests cover missing verifiers, asymmetric arm
failures, order alternation, insufficient-evidence refusal and artifact
provenance/stability.
"""

from __future__ import annotations

import dataclasses
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_foundry.config import Config
from agent_foundry.eval import build_artifact, run_eval
from agent_foundry.indexer import build_index, write_index

ROOT = Path(__file__).resolve().parent.parent
GENERIC_MARKER = "You are a helpful assistant"


def _cfg(tmp: Path) -> Config:
    index_path = tmp / "index.json"
    write_index(build_index(ROOT / "skills"), index_path)
    base = Config()
    core = dataclasses.replace(
        base.core, index_path=str(index_path), skills_dir=str(ROOT / "skills")
    )
    return dataclasses.replace(base, core=core)


def _tasks(tmp: Path, tasks: list[dict]) -> Path:
    path = tmp / "tasks.json"
    path.write_text(json.dumps(tasks), encoding="utf-8")
    return path


def _is_with_arm(messages: list[dict]) -> bool:
    joined = " ".join(str(m.get("content", "")) for m in messages)
    return GENERIC_MARKER not in joined


def _provider(text_with: str, text_without: str):
    calls: list[str] = []

    def completion(messages, **kwargs):
        arm = "with_skill" if _is_with_arm(messages) else "no_skill"
        calls.append(arm)
        text = text_with if arm == "with_skill" else text_without
        return (text, 12, 0.001, {"prompt_tokens": 5, "completion_tokens": 7})

    completion.calls = calls  # type: ignore[attr-defined]
    return completion


class HarnessEvidenceTests(unittest.TestCase):
    def test_missing_verifier_is_unscored_and_lift_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            cfg = _cfg(tmp)
            tasks = _tasks(
                tmp,
                [{"id": "t1", "prompt": "hello", "skill": "api-design"}],
            )
            with patch("agent_foundry.executor.complete", _provider("ok", "ok")):
                result = run_eval(
                    tasks,
                    cfg=cfg,
                    min_paired_sample=1,
                    write_artifact=False,
                )
            self.assertEqual(result["status"], "insufficient_evidence")
            self.assertIsNone(result["skill_lift"])
            self.assertIsNone(result["tasks"][0]["with_skill_pass"])
            self.assertIsNone(result["tasks"][0]["no_skill_pass"])
            self.assertEqual(result["counters"]["with_skill"]["unscored"], 1)
            self.assertIn("sample_below_minimum", result["reasons"])

    def test_invalid_verifier_never_becomes_a_failure_score(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            cfg = _cfg(tmp)
            tasks = _tasks(
                tmp,
                [
                    {
                        "id": "t1",
                        "prompt": "hello",
                        "skill": "api-design",
                        "expect": {"kind": "nonsense", "value": "x"},
                    }
                ],
            )
            with patch("agent_foundry.executor.complete", _provider("ok", "ok")):
                result = run_eval(tasks, cfg=cfg, min_paired_sample=1, write_artifact=False)
            self.assertIsNone(result["tasks"][0]["with_skill_pass"])
            self.assertIn("invalid_verifier", result["reasons"])
            self.assertIsNone(result["skill_lift"])

    def test_asymmetric_arm_failure_is_not_counted_as_failure(self):
        def completion(messages, **kwargs):
            if _is_with_arm(messages):
                raise RuntimeError("provider down for the skill arm")
            return ("pagination answer", 12, 0.001, {"prompt_tokens": 5})

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            cfg = _cfg(tmp)
            tasks = _tasks(
                tmp,
                [
                    {
                        "id": "t1",
                        "prompt": "hello",
                        "skill": "api-design",
                        "expect": {"kind": "contains", "value": "pagination"},
                    }
                ],
            )
            with patch("agent_foundry.executor.complete", completion):
                result = run_eval(tasks, cfg=cfg, min_paired_sample=1, write_artifact=False)
            task = result["tasks"][0]
            self.assertEqual(task["with_skill"]["state"], "provider_failure")
            self.assertEqual(task["no_skill"]["state"], "pass")
            self.assertIsNone(task["with_skill_pass"])
            self.assertFalse(task["scored"])
            self.assertEqual(result["counters"]["with_skill"]["provider_failure"], 1)
            self.assertEqual(result["counters"]["with_skill"]["fail"], 0)
            self.assertEqual(result["status"], "insufficient_evidence")
            self.assertIn("provider_failure_in_arm", result["reasons"])
            self.assertIsNone(result["skill_lift"])

    def test_alternating_arm_order(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            cfg = _cfg(tmp)
            tasks = _tasks(
                tmp,
                [
                    {
                        "id": "a",
                        "prompt": "first",
                        "skill": "api-design",
                        "expect": {"kind": "contains", "value": "ok"},
                    },
                    {
                        "id": "b",
                        "prompt": "second",
                        "skill": "api-design",
                        "expect": {"kind": "contains", "value": "ok"},
                    },
                ],
            )
            provider = _provider("ok", "ok")
            with patch("agent_foundry.executor.complete", provider):
                result = run_eval(tasks, cfg=cfg, min_paired_sample=1, write_artifact=False)
            self.assertEqual(result["tasks"][0]["order"], ["with_skill", "no_skill"])
            self.assertEqual(result["tasks"][1]["order"], ["no_skill", "with_skill"])
            # Simulation order as actually dispatched follows the recorded order.
            self.assertEqual(provider.calls, ["with_skill", "no_skill", "no_skill", "with_skill"])

    def test_insufficient_sample_refuses_lift(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            cfg = _cfg(tmp)
            tasks = _tasks(
                tmp,
                [
                    {
                        "id": "a",
                        "prompt": "one",
                        "skill": "api-design",
                        "expect": {"kind": "contains", "value": "pagination"},
                    },
                    {
                        "id": "b",
                        "prompt": "two",
                        "skill": "api-design",
                        "expect": {"kind": "contains", "value": "pagination"},
                    },
                ],
            )
            with patch(
                "agent_foundry.executor.complete",
                _provider("pagination", "pagination"),
            ):
                result = run_eval(tasks, cfg=cfg, min_paired_sample=8, write_artifact=False)
            self.assertEqual(result["status"], "insufficient_evidence")
            self.assertEqual(result["scored"], 2)
            self.assertIsNone(result["skill_lift"])
            self.assertIn("sample_below_minimum", result["reasons"])

    def test_valid_run_reports_symmetric_lift(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            cfg = _cfg(tmp)
            tasks = _tasks(
                tmp,
                [
                    {
                        "id": f"t{i}",
                        "prompt": f"task {i}",
                        "skill": "api-design",
                        "expect": {"kind": "contains", "value": "pagination"},
                    }
                    for i in range(3)
                ],
            )
            with patch(
                "agent_foundry.executor.complete",
                _provider("pagination cursor", "nothing useful"),
            ):
                result = run_eval(tasks, cfg=cfg, min_paired_sample=3, write_artifact=False)
            self.assertEqual(result["status"], "valid")
            self.assertEqual(result["scored"], 3)
            self.assertEqual(result["pairs"]["with_only"], 3)
            self.assertEqual(result["with_skill_pass_rate"], 1.0)
            self.assertEqual(result["no_skill_pass_rate"], 0.0)
            self.assertEqual(result["skill_lift"], 1.0)
            self.assertEqual(result["cost"]["cost_status"], "reported")
            self.assertGreater(result["cost"]["total_usd"], 0)


class ArtifactTests(unittest.TestCase):
    def _run(self, tmp: Path, **kwargs):
        cfg = _cfg(tmp)
        tasks = _tasks(
            tmp,
            [
                {
                    "id": "t1",
                    "prompt": "hello",
                    "skill": "api-design",
                    "expect": {"kind": "contains", "value": "ok"},
                }
            ],
        )
        with patch("agent_foundry.executor.complete", _provider("ok", "ok")):
            return run_eval(tasks, cfg=cfg, min_paired_sample=1, **kwargs)

    def test_artifact_is_written_and_stable(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            out = tmp / "evals"
            kwargs = {
                "artifact_dir": out,
                "run_id": "run-fixed",
                "revision": "rev-fixed",
                "created_at": "2026-01-01T00:00:00+00:00",
            }
            first = self._run(tmp, **kwargs)
            path = Path(first["artifact_path"])
            self.assertTrue(path.is_file())
            raw_first = path.read_bytes()
            self._run(tmp, **kwargs)
            self.assertEqual(raw_first, path.read_bytes())
            artifact = json.loads(raw_first)
            for key in (
                "schema_version",
                "run_id",
                "created_at",
                "revision",
                "settings",
                "arms",
                "counters",
                "paired",
                "cost",
                "results",
            ):
                self.assertIn(key, artifact)
            self.assertEqual(artifact["revision"], "rev-fixed")
            self.assertEqual(artifact["run_id"], "run-fixed")
            self.assertEqual(artifact["schema_version"], 1)
            self.assertEqual(
                artifact["arms"]["with_skill"]["hash"] != artifact["arms"]["no_skill"]["hash"],
                True,
            )
            self.assertEqual(artifact["settings"]["min_paired_sample"], 1)
            self.assertEqual(artifact["results"][0]["order"], ["with_skill", "no_skill"])

    def test_build_artifact_is_pure(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            result = self._run(tmp, write_artifact=False)
            settings = result["settings"]
            with_skill_ids = [
                r["skill"] for r in result["tasks"] if r["skill"] != "generic-reasoning"
            ]
            common = {
                "results": result["tasks"],
                "with_counters": result["counters"]["with_skill"],
                "without_counters": result["counters"]["no_skill"],
                "paired_count": result["scored"],
                "with_pass": result["pairs"]["with_only"] + result["pairs"]["both_pass"],
                "without_pass": result["pairs"]["without_only"] + result["pairs"]["both_pass"],
                "cost": result["cost"],
                "status": result["status"],
                "reasons": result["reasons"],
                "settings": settings,
                "run_id": "fixed",
                "revision": "rev",
                "created_at": "2026-01-01T00:00:00+00:00",
                "tasks_path": "tasks.json",
                "task_ids": [r["id"] for r in result["tasks"]],
                "with_skill_ids": with_skill_ids,
                "hashes": {"api-design": "sha"},
            }
            first = build_artifact(**common)
            second = build_artifact(**common)
            self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
