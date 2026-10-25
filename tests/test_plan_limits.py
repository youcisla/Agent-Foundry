"""T08: one bounded ranking/selection contract across transports."""

import dataclasses
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from agent_foundry.config import Config
from agent_foundry.executor import execute
from agent_foundry.models import (
    ExecuteRequest,
    PlanRequest,
    SkillIndex,
    SkillManifest,
)
from agent_foundry.planner import plan


def _index() -> SkillIndex:
    skills = [
        SkillManifest(
            id="alpha-skill",
            name="Alpha",
            description="api design",
            trigger_patterns=["api"],
            location="alpha-skill/SKILL.md",
        ),
        SkillManifest(
            id="beta-skill",
            name="Beta",
            description="api review",
            trigger_patterns=["api"],
            location="beta-skill/SKILL.md",
        ),
        SkillManifest(
            id="gamma-skill",
            name="Gamma",
            description="api testing",
            trigger_patterns=["api"],
            location="gamma-skill/SKILL.md",
        ),
    ]
    return SkillIndex(
        generated_at=datetime.now(),
        skills=skills,
        skill_paths={s.id: s.location for s in skills},
    )


class PlanLimitTests(unittest.TestCase):
    def test_request_limit_overrides_config_default(self):
        cfg = dataclasses.replace(Config().planner, max_results=1)
        resp = plan(PlanRequest(prompt="api", max_results=3), _index(), cfg)
        self.assertEqual(len(resp.results), 3)

    def test_limit_applied_after_ranking(self):
        cfg = Config().planner
        full = plan(PlanRequest(prompt="api", max_results=3), _index(), cfg)
        one = plan(PlanRequest(prompt="api", max_results=1), _index(), cfg)
        self.assertEqual(len(one.results), 1)
        self.assertEqual(one.results[0].skill_id, full.results[0].skill_id)

    def test_out_of_range_limits_fail(self):
        for value in (0, -1, 1001):
            with self.assertRaises(ValueError):
                plan(
                    PlanRequest(prompt="api", max_results=value),
                    _index(),
                    Config().planner,
                )

    def test_unknown_skill_never_calls_provider(self):
        with tempfile.TemporaryDirectory() as d:
            with patch("agent_foundry.executor.complete") as complete:
                resp = execute(
                    ExecuteRequest(skill_id="typo-skill", prompt="p"),
                    model="test-model",
                    skill_paths={},
                    db_path=Path(d) / "log.db",
                )
            complete.assert_not_called()
            self.assertFalse(resp.success)
            self.assertEqual(resp.failure_kind, "unknown_skill")
            self.assertIn("typo-skill", resp.error)

    def test_reserved_generic_id_still_runs(self):
        with patch("agent_foundry.executor.complete", return_value=("ok", 3, 0.0)):
            resp = execute(
                ExecuteRequest(skill_id="generic-reasoning", prompt="p"),
                model="test-model",
                skill_paths={},
            )
        self.assertTrue(resp.success)
        self.assertTrue(resp.was_fallback)


if __name__ == "__main__":
    unittest.main()
