import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from frontmatter_lite import parse_frontmatter as parse_lite  # noqa: E402
from agent_foundry.indexer import parse_frontmatter, summarize_description  # noqa: E402


class FrontmatterTests(unittest.TestCase):
    def test_plain_multiline_description(self):
        text = (
            "---\n"
            "name: sample\n"
            "description: First line of the description\n"
            "  second line continues\n"
            "  third line ends here.\n"
            "version: 1.0.0\n"
            "---\n"
            "body\n"
        )
        fm, body = parse_lite(text)
        self.assertEqual(
            fm["description"],
            "First line of the description second line continues third line ends here.",
        )
        self.assertEqual(fm["name"], "sample")
        self.assertEqual(body, "body\n")

    def test_single_quoted_multiline_description(self):
        text = (
            "---\n"
            "name: sample\n"
            "description: 'Design APIs: resources, errors,\n"
            "  versioning, pagination.'\n"
            "version: 1.0.0\n"
            "---\n"
        )
        fm, _ = parse_lite(text)
        self.assertEqual(
            fm["description"],
            "Design APIs: resources, errors, versioning, pagination.",
        )

    def test_double_quoted_multiline_description(self):
        text = (
            "---\n"
            "description: \"First line,\n"
            "  second line.\"\n"
            "---\n"
        )
        fm, _ = parse_lite(text)
        self.assertEqual(fm["description"], "First line, second line.")

    def test_indexer_parser_matches_lite_parser(self):
        text = (
            "---\n"
            "name: sample\n"
            "description: 'First line,\n"
            "  second line.'\n"
            "---\n"
        )
        self.assertEqual(parse_frontmatter(text)["description"], "First line, second line.")
        self.assertEqual(parse_lite(text)[0]["description"], "First line, second line.")

    def test_summarize_description_marks_truncation(self):
        short = "Short description."
        self.assertEqual(summarize_description(short), short)
        long = "A long description that should be shortened at a word boundary " * 3
        result = summarize_description(long)
        self.assertLessEqual(len(result), 80)
        self.assertTrue(result.endswith("…"))


if __name__ == "__main__":
    unittest.main()
