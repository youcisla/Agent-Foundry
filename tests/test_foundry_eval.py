"""Compatibility tests for the scripts/foundry-eval.py shim (N16).

The content checks live in tests/test_foundry_lint.py. This module keeps the
old command name honest: the shim must load the new lint, accept the old
flags, and preserve the old exit codes and summary line.
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"


def _load_shim():
    spec = importlib.util.spec_from_file_location(
        "foundry_eval_shim_tests", SCRIPTS / "foundry-eval.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


SHIM = _load_shim()


class FoundryEvalShimTests(unittest.TestCase):
    def setUp(self):
        self.lint = SHIM._load_lint()

    def test_shim_loads_the_content_lint(self):
        self.assertTrue(hasattr(self.lint, "run"))
        self.assertTrue(hasattr(self.lint, "SKILL_CHECKS"))
        self.assertGreaterEqual(len(self.lint.SKILL_CHECKS), 10)

    def test_old_target_flag_still_works(self):
        target = ROOT / "skills" / "core" / "anti-slop"
        self.assertEqual(self.lint.main(["--target", str(target)], program="foundry-eval"), 0)

    def test_old_flags_are_accepted(self):
        target = ROOT / "skills" / "core" / "verify-first"
        self.assertEqual(
            self.lint.main(
                ["--allow-tool-vocab", "--target", str(target)],
                program="foundry-eval",
            ),
            0,
        )

    def test_missing_target_exits_two(self):
        self.assertEqual(
            self.lint.main(["--target", str(ROOT / "no-such-skill")], program="foundry-eval"),
            2,
        )


if __name__ == "__main__":
    unittest.main()
