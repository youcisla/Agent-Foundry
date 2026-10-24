import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "foundry_eval", ROOT / "scripts" / "foundry-eval.py"
)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


class FoundryEvalTests(unittest.TestCase):
    def test_duplicate_ratio(self):
        body = "\n".join(["a" * 25, "a" * 25, "a" * 25, "b" * 25])
        self.assertAlmostEqual(MODULE.duplicate_line_ratio(body), 0.5)

    def test_secret_scan(self):
        self.assertEqual(MODULE.secret_errors("ordinary prose"), [])
        errors = MODULE.secret_errors(
            "token sk-ant-abcdefghijklmnopqrstuvwxyz012345"
        )
        self.assertTrue(errors)
