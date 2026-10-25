import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _skill(root: Path, parts: str, name: str = "d") -> None:
    folder = root.joinpath(*parts.split("/"))
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: test skill\n---\nbody\n", encoding="utf-8"
    )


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


class IndexLifecycleTests(unittest.TestCase):
    def test_duplicate_ids_reported_not_overwritten(self):
        from agent_foundry.indexer import build_index

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            _skill(root, "x/dup", "dup")
            _skill(root, "y/dup", "dup")
            lenient = build_index(root)
            self.assertTrue(any("duplicate skill id" in w for w in lenient.warnings))
            ids = [s.id for s in lenient.skills]
            self.assertEqual(ids.count("dup"), 1)
            with self.assertRaises(ValueError):
                build_index(root, strict=True)

    def test_malformed_skill_is_reported(self):
        from agent_foundry.indexer import build_index

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            folder = root / "broken"
            folder.mkdir(parents=True)
            (folder / "SKILL.md").write_text("no frontmatter here", encoding="utf-8")
            idx = build_index(root)
            self.assertTrue(any("no frontmatter" in w for w in idx.warnings))

    def test_addition_invalidates_cached_index(self):
        from agent_foundry.indexer import _stats_match, build_index, write_index

        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "skills"
            _skill(root, "one", "one")
            idx = build_index(root)
            write_index(idx, Path(d) / "index.json")
            self.assertTrue(_stats_match(idx))
            # Filesystem mtimes can be coarse; force a distinct root time.
            import os

            os.utime(root, ns=(idx.root_mtime_ns + 10_000_000,) * 2)
            self.assertFalse(_stats_match(idx))

    def test_flat_optional_skill_category(self):
        from agent_foundry.indexer import build_index

        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "skills"
            _skill(root, "optional/alpha", "alpha")
            _skill(root, "core/beta", "beta")
            idx = build_index(root)
            categories = {s.id: s.category for s in idx.skills}
            self.assertEqual(categories["alpha"], "optional")
            self.assertEqual(categories["beta"], "core")


if __name__ == "__main__":
    unittest.main()
