import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class SkillIndexTests(unittest.TestCase):
    def test_compact_index_marks_truncation(self):
        lines = (ROOT / "hooks" / "skill-index.txt").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 41)
        for line in lines:
            self.assertIn(": ", line)
            description = line.split(": ", 1)[1]
            self.assertTrue(
                description.endswith(("…", ".", "!", "?")),
                f"line is cut without an ellipsis or sentence end: {line}",
            )

    def test_full_index_keeps_multiline_description(self):
        text = (ROOT / "hooks" / "skill-index-full.txt").read_text(encoding="utf-8")
        self.assertIn("defensive over-engineering", text)
        self.assertIn("rate-limit headers", text)


if __name__ == "__main__":
    unittest.main()
