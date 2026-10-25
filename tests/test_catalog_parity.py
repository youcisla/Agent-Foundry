"""Golden parity tests for the single catalog parser (N11).

The runtime indexer, the build-time indexer, and the site-side parser must
agree on the same 41 files. These tests are the contract that stops the
duplicate parsers from drifting apart again.
"""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from frontmatter_lite import parse_frontmatter as parse_lite

from agent_foundry import catalog
from agent_foundry.indexer import _stats_match, build_index, write_index

SKILLS_DIR = ROOT / "skills"


def _load_scripts_indexer():
    spec = importlib.util.spec_from_file_location("scripts_indexer", SCRIPTS / "indexer.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SCRIPTS_INDEXER = _load_scripts_indexer()

PARITY_FIELDS = (
    "id",
    "name",
    "description",
    "version",
    "license",
    "category",
    "trigger_patterns",
    "estimated_token_cost",
    "estimated_time_seconds",
    "source",
    "status",
    "sha256",
)


class CatalogParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = sorted(SKILLS_DIR.rglob("SKILL.md"))
        cls.runtime = {
            manifest.id: manifest
            for manifest in build_index(SKILLS_DIR).skills
            if not manifest.is_fallback
        }

    def test_corpus_has_41_skills(self):
        self.assertEqual(len(self.files), 41)
        self.assertEqual(len(self.runtime), 41)

    def test_all_41_files_build_identical_records(self):
        script_ids = set()
        for path in self.files:
            with self.subTest(skill=path.parent.name):
                entry = catalog.load_skill(path, repo_root=ROOT)
                script_manifest = SCRIPTS_INDEXER.build_manifest(path)
                runtime_manifest = self.runtime[entry.manifest["id"]]
                self.assertIsNotNone(script_manifest)
                script_ids.add(script_manifest["id"])
                runtime_dict = runtime_manifest.model_dump(mode="json")
                for field in PARITY_FIELDS:
                    self.assertEqual(
                        runtime_dict[field],
                        script_manifest[field],
                        f"{path.parent.name}: field {field} diverged",
                    )
                    self.assertEqual(
                        script_manifest[field],
                        entry.manifest[field],
                        f"{path.parent.name}: catalog field {field} diverged",
                    )
                self.assertEqual(
                    script_manifest["author"],
                    entry.manifest["author"],
                    f"{path.parent.name}: author diverged",
                )
        self.assertEqual(script_ids, set(self.runtime))

    def test_site_parser_still_agrees_on_authored_scalars(self):
        for path in self.files:
            with self.subTest(skill=path.parent.name):
                text = path.read_text(encoding="utf-8")
                catalog_fm, catalog_body = catalog.parse_document(text)
                site_fm, site_body = parse_lite(text)
                self.assertIsNotNone(catalog_fm)
                self.assertIsNotNone(site_fm)
                for key in (
                    "name",
                    "description",
                    "version",
                    "author",
                    "license",
                    "status",
                    "source",
                ):
                    self.assertEqual(
                        str(catalog_fm.get(key, "")).strip(),
                        str(site_fm.get(key, "")).strip(),
                        f"{path.parent.name}: {key} differs from frontmatter_lite",
                    )
                self.assertEqual(catalog_body, site_body)

    def test_trigger_grammar_covers_every_description(self):
        for path in self.files:
            with self.subTest(skill=path.parent.name):
                entry = catalog.load_skill(path)
                description = entry.frontmatter.get("description", "")
                clauses = catalog.trigger_clauses(str(description))
                self.assertGreaterEqual(len(clauses), 1)
                self.assertTrue(entry.manifest["trigger_patterns"])
                if path.parent.name not in {"funnel-pr-guard"}:
                    self.assertEqual(len(clauses), 1, "expected exactly one trigger clause")

    def test_scripts_indexer_record_has_schema_required_fields(self):
        required = (
            "id",
            "name",
            "description",
            "author",
            "execution_type",
            "trigger_patterns",
            "estimated_token_cost",
            "estimated_time_seconds",
        )
        for path in self.files:
            with self.subTest(skill=path.parent.name):
                manifest = SCRIPTS_INDEXER.build_manifest(path)
                self.assertIsNotNone(manifest)
                for field in required:
                    self.assertIn(field, manifest)
                self.assertEqual(SCRIPTS_INDEXER.validate_manifest(manifest), [])


class FrontmatterFixtures(unittest.TestCase):
    def test_nested_mapping_and_block_list(self):
        fm = catalog.parse_frontmatter(
            "---\n"
            "name: nested\n"
            "metadata:\n"
            "  owner: foundry\n"
            "  tags:\n"
            "    - one\n"
            "    - two\n"
            "tags: [a, b]\n"
            "---\nbody\n"
        )
        self.assertEqual(fm["name"], "nested")
        self.assertEqual(fm["metadata"], {"owner": "foundry", "tags": ["one", "two"]})
        self.assertEqual(fm["tags"], ["a", "b"])

    def test_folded_and_quoted_multiline_description(self):
        folded = catalog.parse_frontmatter(
            "---\nname: x\ndescription: First line\n  second line.\n---\n"
        )
        self.assertEqual(folded["description"], "First line second line.")
        quoted = catalog.parse_frontmatter(
            "---\nname: x\ndescription: 'First line,\n  second line.'\n---\n"
        )
        self.assertEqual(quoted["description"], "First line, second line.")

    def test_crlf_document(self):
        fm, body = catalog.parse_document("---\r\nname: crlf\r\ndescription: d\r\n---\r\nbody\r\n")
        self.assertEqual(fm["name"], "crlf")
        self.assertEqual(body.strip(), "body")

    def test_missing_frontmatter_is_reported(self):
        self.assertIsNone(catalog.parse_frontmatter("no frontmatter here"))
        fm, body = catalog.parse_document("just a body")
        self.assertIsNone(fm)
        self.assertEqual(body, "just a body")


class TriggerGrammarFixtures(unittest.TestCase):
    FORMS = (
        "Use when reviewing a diff.",
        "Use on any non-trivial reasoning task.",
        "Use for any agent loop that spends money.",
        "Use before declaring a task complete.",
        "Use after a prior verification claimed a finding.",
        "Apply on any UI or copy that a human reads.",
        "Apply before committing to any claim.",
        "Use whenever a diff touches conversion-critical paths.",
        "Use PROACTIVELY when the user shares a stack trace.",
        "Use at the end of a multi-step project.",
    )

    def test_accepted_trigger_forms(self):
        for description in self.FORMS:
            with self.subTest(description=description):
                clauses = catalog.trigger_clauses(description)
                self.assertEqual(len(clauses), 1, description)
                self.assertTrue(catalog.derive_triggers(description))

    def test_legacy_clause_less_description_keeps_fallback(self):
        triggers = catalog.derive_triggers(
            "Plan first, then act. State the plan before the first tool call."
        )
        self.assertEqual(triggers, [r"\bplan\s+first\s+then"])

    def test_multiple_trigger_sentences_are_counted(self):
        clauses = catalog.trigger_clauses(
            "Handles X. Use whenever a diff touches auth. Use when reviewing billing."
        )
        self.assertEqual(len(clauses), 2)
        self.assertEqual(clauses[0], "a diff touches auth")
        self.assertEqual(clauses[1], "reviewing billing")

    def test_trigger_pieces_match_legacy_splitting(self):
        pieces = catalog.trigger_pieces(
            "caching model results, latency, or artifacts: build a value"
        )
        self.assertEqual(
            pieces,
            [
                "caching model results",
                "latency",
                "or artifacts: build a value",
            ],
        )


class CacheLifecycleFixtures(unittest.TestCase):
    def _write_skill(self, root: Path, category: str, name: str) -> Path:
        folder = root / category / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Use when testing {name}.\n---\nbody\n",
            encoding="utf-8",
        )
        return folder / "SKILL.md"

    def test_grouped_addition_invalidates_cache(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "skills"
            self._write_skill(root, "core", "one")
            optional = root / "optional"
            optional.mkdir()
            index = build_index(root)
            index_path = Path(temp) / "index.json"
            write_index(index, index_path)
            self.assertTrue(_stats_match(index))

            self._write_skill(root, "optional", "two")
            # Restore the root directory mtime to prove the cache does not
            # rely on the root alone; the new file lives in a grandchild.
            os.utime(root, ns=(index.root_mtime_ns, index.root_mtime_ns))
            self.assertFalse(_stats_match(index))

    def test_edit_and_deletion_invalidate_cache(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "skills"
            first = self._write_skill(root, "core", "one")
            self._write_skill(root, "core", "two")
            index = build_index(root)
            self.assertTrue(_stats_match(index))
            first.write_text(first.read_text(encoding="utf-8") + "more\n", encoding="utf-8")
            self.assertFalse(_stats_match(index))
            rebuild = build_index(root)
            self.assertTrue(_stats_match(rebuild))
            first.unlink()
            self.assertFalse(_stats_match(rebuild))


if __name__ == "__main__":
    unittest.main()
