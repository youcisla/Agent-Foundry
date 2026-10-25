"""T07: config save/load round-trips and strict/permissive validation."""

import dataclasses
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_foundry.config import SCHEMA_VERSION, Config


class ConfigRoundTripTests(unittest.TestCase):
    def test_round_trip_preserves_every_option(self):
        prompt = 'line one\nline two "quoted" \\ backslash\tünïcode ✓'
        core = dataclasses.replace(
            Config().core,
            token_budget=42,
            fallback_llms=["a-model", "b-model"],
            daemon_trusted_hosts=["localhost"],
            output_preview_chars=123,
        )
        planner = dataclasses.replace(
            Config().planner,
            max_results=9,
            cost_penalty_divisor=12.5,
            semantic_model="model/with spaces",
        )
        original = dataclasses.replace(
            Config(), core=core, planner=planner, fallback_system_prompt=prompt
        )
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.toml"
            original.save(path)
            loaded = Config.load(path)
        self.assertEqual(loaded.core, core)
        self.assertEqual(loaded.planner, planner)
        self.assertEqual(loaded.fallback_system_prompt, prompt)
        self.assertEqual(loaded.schema_version, SCHEMA_VERSION)

    def test_root_keys_not_bound_to_planner_table(self):
        cfg = dataclasses.replace(Config(), fallback_system_prompt="root prompt")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.toml"
            cfg.save(path)
            text = path.read_text(encoding="utf-8")
            loaded = Config.load(path)
        planner_block = text.split("[planner]", 1)[1]
        self.assertNotIn("fallback_system_prompt", planner_block)
        self.assertEqual(loaded.fallback_system_prompt, "root prompt")
        self.assertEqual(loaded.planner.max_results, Config().planner.max_results)

    def test_strict_rejects_bad_type_and_range(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.toml"
            path.write_text(
                "[core]\nstrict_config = true\n"
                'daemon_port = 99999\noutput_preview_chars = "many"\n'
                "unknown_key = 1\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                Config.load(path)

    def test_permissive_warns_and_keeps_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.toml"
            path.write_text(
                "[core]\ndaemon_port = 99999\nunknown_key = 1\n",
                encoding="utf-8",
            )
            with patch("builtins.print"):
                loaded = Config.load(path)
        self.assertEqual(loaded.core.daemon_port, Config().core.daemon_port)

    def test_future_schema_refused_in_strict_mode(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.toml"
            path.write_text(
                f"schema_version = {SCHEMA_VERSION + 1}\n[core]\n",
                encoding="utf-8",
            )
            with (
                patch.dict(os.environ, {"AGENT_FOUNDRY_STRICT_CONFIG": "1"}),
                self.assertRaises(ValueError),
            ):
                Config.load(path)

    def test_int_float_promotion(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.toml"
            path.write_text("[planner]\ncost_penalty_divisor = 100\n", encoding="utf-8")
            loaded = Config.load(path)
        self.assertEqual(loaded.planner.cost_penalty_divisor, 100.0)
        self.assertIsInstance(loaded.planner.cost_penalty_divisor, float)


if __name__ == "__main__":
    unittest.main()
