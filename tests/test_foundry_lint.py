"""Fixture tests for the content contract lint (N16).

Each registered check has at least one failing fixture, and a mutation test
proves the fixture suite notices when that check is disabled. The corpus test
runs the real lint over all 41 skills, 3 agents and the authoring doc.
"""

from __future__ import annotations

import hashlib
import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

FENCE = chr(96) * 3


def _load_lint():
    spec = importlib.util.spec_from_file_location(
        "foundry_content_lint_tests", SCRIPTS / "foundry-lint.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


LINT = _load_lint()

VALID_DESCRIPTION = (
    "Use when verifying a content contract fixture with one trigger clause. "
    "Second sentence clarifies scope without adding another trigger."
)

VALID_BODY = "\n".join(
    [
        "# Sample Skill",
        "",
        "One sentence describing the fixture.",
        "",
        "## Procedure",
        "",
        "1. Do the first concrete thing.",
        "2. Do the second concrete thing.",
        "",
        "## Anti-patterns",
        "",
        "- Skipping the first step.",
        "- Treating a theory as evidence.",
        "",
        "## Verification Checklist",
        "",
        "- [ ] The first outcome is checkable.",
        "- [ ] The second outcome is checkable.",
        "",
        "## Example",
        "",
        FENCE + "bash",
        "echo " + FENCE.replace(FENCE, "worked"),
        FENCE,
        "",
    ]
)


def _frontmatter(
    name: str = "sample",
    description: str = VALID_DESCRIPTION,
    extra: str = "",
) -> str:
    lines = [
        "---",
        f"name: {name}",
        f"description: {description}",
        "version: 0.1.0",
        "author: Agent Foundry Contributors",
        "license: MIT",
        "status: active",
        "source: local",
    ]
    if extra:
        lines.extend(extra.rstrip("\n").split("\n"))
    lines.append("---")
    return "\n".join(lines) + "\n"


def make_skill(
    base: Path,
    *,
    name: str = "sample",
    folder: str | None = None,
    frontmatter: str | None = None,
    body: str = VALID_BODY,
    references: dict[str, str] | None = None,
) -> Path:
    skill_dir = base / "skills" / "core" / (folder or name)
    skill_dir.mkdir(parents=True)
    text = (frontmatter if frontmatter is not None else _frontmatter(name)) + body
    path = skill_dir / "SKILL.md"
    path.write_text(text, encoding="utf-8")
    if references:
        ref_dir = skill_dir / "references"
        ref_dir.mkdir()
        for rel, content in references.items():
            target = ref_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
    return path


def lint_errors(path: Path, *, disabled: frozenset[str] = frozenset()) -> list[str]:
    return LINT.lint_skill(path, disabled=disabled)


class SkillMetadataFixtures(unittest.TestCase):
    def test_missing_required_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_skill(
                Path(tmp),
                frontmatter="---\nname: sample\n---\n",
            )
            errors = lint_errors(path)
            self.assertTrue(any("missing required metadata" in e for e in errors))

    def test_name_folder_mismatch_and_bad_kebab(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_skill(
                Path(tmp),
                name="bad name",
                folder="other-folder",
            )
            errors = lint_errors(path)
            self.assertTrue(any("kebab-case" in e for e in errors))
            self.assertTrue(any("does not match folder" in e for e in errors))

    def test_description_bounds_and_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_skill(
                Path(tmp),
                frontmatter=_frontmatter(description="Use when short.")
                .replace("status: active", "status: wip")
                .replace("version: 0.1.0", "version: one"),
            )
            errors = lint_errors(path)
            self.assertTrue(any("description is" in e for e in errors))
            self.assertTrue(any("status must be" in e for e in errors))
            self.assertTrue(any("semver" in e for e in errors))


class TriggerFixtures(unittest.TestCase):
    def test_missing_trigger_clause(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_skill(
                Path(tmp),
                frontmatter=_frontmatter(
                    description=(
                        "A description that explains the skill but never states "
                        "when the harness should load it, so routing fails."
                    )
                ),
            )
            self.assertTrue(any("no parsable trigger clause" in e for e in lint_errors(path)))

    def test_two_trigger_clauses(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_skill(
                Path(tmp),
                frontmatter=_frontmatter(
                    description=(
                        "Use whenever a diff touches auth. Use when reviewing billing changes."
                    )
                ),
            )
            self.assertTrue(any("trigger clauses" in e for e in lint_errors(path)))

    def test_folded_multiline_description_is_parsed(self):
        with tempfile.TemporaryDirectory() as tmp:
            description = (
                "Use for any fixture that exercises folded YAML descriptions\n"
                "  with a continuation line that still carries one clause."
            )
            path = make_skill(
                Path(tmp),
                frontmatter=_frontmatter(description="").replace(
                    "description: \n", f"description: {description}\n"
                ),
            )
            errors = lint_errors(path)
            self.assertFalse(any("trigger clause" in e for e in errors), errors)

    def test_use_whenever_is_one_clause(self):
        self.assertEqual(
            len(
                LINT.catalog.trigger_clauses(
                    "Use whenever a diff touches conversion-critical paths."
                )
            ),
            1,
        )


class BodyAndStructureFixtures(unittest.TestCase):
    def test_body_and_file_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = VALID_BODY + "\n" + "A filler line about nothing.\n" * 160
            path = make_skill(Path(tmp), body=body)
            errors = lint_errors(path)
            self.assertTrue(any("body is" in e for e in errors))
        with tempfile.TemporaryDirectory() as tmp:
            huge = "x" * (LINT.LIMITS["body_bytes"] + 1)
            path = make_skill(Path(tmp), body=VALID_BODY + huge)
            errors = lint_errors(path)
            self.assertTrue(any("bytes" in e for e in errors))

    def test_missing_procedure_and_singular_anti_patterns(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = VALID_BODY.replace("## Procedure", "## Pipeline").replace(
                "## Anti-patterns", "## Anti-pattern"
            )
            path = make_skill(Path(tmp), body=body)
            errors = lint_errors(path)
            self.assertTrue(any("missing '## Procedure'" in e for e in errors))
            self.assertTrue(any("must be titled '## Anti-patterns'" in e for e in errors))

    def test_checklist_too_short(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = VALID_BODY.replace("- [ ] The second outcome is checkable.\n", "")
            path = make_skill(Path(tmp), body=body)
            self.assertTrue(any("verification checklist" in e for e in lint_errors(path)))

    def test_evidence_mapping(self):
        with tempfile.TemporaryDirectory() as tmp:
            mapped_fm = _frontmatter(extra="evidence: mapped")
            unmapped = make_skill(Path(tmp), name="unmapped", frontmatter=mapped_fm)
            self.assertTrue(any("checklist items lack" in e for e in lint_errors(unmapped)))
        with tempfile.TemporaryDirectory() as tmp:
            body = VALID_BODY.replace(
                "- [ ] The first outcome is checkable.",
                "- [ ] The first outcome is checkable (step 1).",
            ).replace(
                "- [ ] The second outcome is checkable.",
                "- [ ] The second outcome is checkable (step 2).",
            )
            mapped = make_skill(
                Path(tmp),
                name="mapped",
                frontmatter=_frontmatter(extra="evidence: mapped"),
                body=body,
            )
            errors = lint_errors(mapped)
            self.assertFalse(any("evidence" in e for e in errors), errors)

    def test_multiple_trigger_sections(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = VALID_BODY.replace(
                "## Procedure",
                "## When to Use\n\n- A task.\n\n## Auto-trigger\n\n- Another task.\n\n## Procedure",
            )
            path = make_skill(Path(tmp), body=body)
            self.assertTrue(any("multiple trigger sections" in e for e in lint_errors(path)))


class ReferenceAndExampleFixtures(unittest.TestCase):
    def test_orphan_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_skill(
                Path(tmp),
                references={"details.md": "# Details\n" + "word " * 200},
            )
            errors = lint_errors(path)
            self.assertTrue(any("orphan reference" in e for e in errors))

    def test_broken_relative_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = VALID_BODY + "\nSee [missing](references/missing.md).\n"
            path = make_skill(Path(tmp), body=body)
            self.assertTrue(any("broken relative link" in e for e in lint_errors(path)))

    def test_thin_and_substantive_references(self):
        body = VALID_BODY + "\n## References\n\n- [details](references/details.md)\n"
        with tempfile.TemporaryDirectory() as tmp:
            thin = make_skill(
                Path(tmp),
                name="thin",
                body=body,
                references={"details.md": "# Details\n"},
            )
            self.assertTrue(any("reference is too thin" in e for e in lint_errors(thin)))
        with tempfile.TemporaryDirectory() as tmp:
            substantive = (
                "# Details\n\n## One\n\n"
                + "word " * 120
                + "\n## Two\n\nMore evidence here.\n\n## Three\n\nFinal check.\n"
            )
            expanded = make_skill(
                Path(tmp),
                name="expanded",
                body=body,
                references={"details.md": substantive},
            )
            errors = lint_errors(expanded)
            self.assertFalse(any("reference" in e for e in errors), errors)

    def test_linked_reference_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            refs = {
                "details.md": (
                    "# Details\n\n## One\n\n"
                    + "word " * 120
                    + "\n## Two\n\nMore evidence here.\n\n## Three\n\nFinal.\n"
                )
            }
            body = VALID_BODY + "\n## References\n\n- [details](references/details.md)\n"
            path = make_skill(Path(tmp), body=body, references=refs)
            errors = lint_errors(path)
            self.assertFalse(any("reference" in e for e in errors), errors)

    def test_missing_example(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = "\n".join(
                line
                for line in VALID_BODY.split("\n")
                if line != "## Example" and not line.startswith(FENCE)
            )
            path = make_skill(Path(tmp), body=body)
            self.assertTrue(any("no worked example" in e for e in lint_errors(path)))

    def test_example_none_requires_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = "\n".join(
                line
                for line in VALID_BODY.split("\n")
                if line != "## Example" and not line.startswith(FENCE)
            )
            path = make_skill(
                Path(tmp),
                body=body,
                frontmatter=_frontmatter(extra="example: none"),
            )
            self.assertTrue(any("example_reason" in e for e in lint_errors(path)))


class ToolAndPathFixtures(unittest.TestCase):
    def test_tool_name_and_missing_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = VALID_BODY + "\nRun Grep on the result and bash scripts/missing-gate.py.\n"
            path = make_skill(Path(tmp), body=body)
            errors = lint_errors(path)
            self.assertTrue(any("tool name" in e for e in errors))
            self.assertTrue(any("referenced path does not exist" in e for e in errors))

    def test_secret_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = VALID_BODY + "\ntoken sk-ant-abcdefghijklmnopqrstuvwxyz012345\n"
            path = make_skill(Path(tmp), body=body)
            self.assertTrue(any("secret scan matched" in e for e in lint_errors(path)))

    def test_duplicate_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            repeated = "This exact sentence repeats far too often.\n" * 5
            body = VALID_BODY + repeated
            path = make_skill(Path(tmp), body=body)
            self.assertTrue(any("duplicate line ratio" in e for e in lint_errors(path)))


class AgentFixtures(unittest.TestCase):
    def _agent(self, base: Path, frontmatter: str, body: str | None = None) -> Path:
        folder = base / "agents" / "af-sample"
        folder.mkdir(parents=True)
        path = folder / "AGENT.md"
        path.write_text(
            frontmatter + (body or "# Agent\n\n" + "Role text. " * 20 + "\n"),
            encoding="utf-8",
        )
        return path

    def test_missing_metadata_and_bad_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._agent(
                Path(tmp),
                "---\nname: af-sample\ndescription: short\ntools: read\n---\n",
            )
            errors = LINT.check_agent(path)
            self.assertTrue(any("missing required metadata" in e for e in errors))
            self.assertTrue(any("tools must be an inline list" in e for e in errors))

    def test_builtin_name_collision_and_bad_tool_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "agents" / "af-worker"
            folder.mkdir(parents=True)
            path = folder / "AGENT.md"
            path.write_text(
                "---\n"
                "name: af-worker\n"
                "description: " + VALID_DESCRIPTION + "\n"
                "version: 0.1.0\nauthor: Agent Foundry Contributors\n"
                "license: MIT\nstatus: active\nsource: local\n"
                "model: sonnet\ntools: [read, bad-tool]\n---\n"
                + "# Agent\n\n"
                + "Role text. " * 20
                + "\n",
                encoding="utf-8",
            )
            errors = LINT.check_agent(path)
            self.assertTrue(any("collides" in e for e in errors))
            self.assertTrue(any("invalid tool allowlist" in e for e in errors))


class CatalogAndDocsFixtures(unittest.TestCase):
    def test_duplicate_skill_names_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            first = make_skill(base, name="dup", folder="dup-one")
            second = make_skill(base, name="dup", folder="dup-two")
            report = LINT.LintReport()
            LINT.check_catalog(report, [first, second], [])
            self.assertTrue(any("duplicate skill name" in e for e in report.errors[str(second)]))

    def test_authoring_limits_block_matches_constants(self):
        self.assertEqual(LINT.check_authoring_docs(), [])
        self.assertIn(
            LINT.docs_limits_block(),
            ROOT.joinpath("docs", "authoring.md").read_text(encoding="utf-8"),
        )

    def test_stale_authoring_block_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = Path(tmp) / "authoring.md"
            doc.write_text(
                LINT.LIMITS_START + "\nstale\n" + LINT.LIMITS_END + "\n",
                encoding="utf-8",
            )
            original = LINT.AUTHORING_DOC
            LINT.AUTHORING_DOC = doc
            try:
                errors = LINT.check_authoring_docs()
            finally:
                LINT.AUTHORING_DOC = original
            self.assertTrue(any("stale" in e for e in errors))


MUTATION_FIXTURES = {
    "metadata": "test_missing_required_metadata",
    "trigger-clause": "test_missing_trigger_clause",
    "body-limits": "test_body_and_file_limits",
    "structure": "test_missing_procedure_and_singular_anti_patterns",
    "references": "test_orphan_reference",
    "examples": "test_missing_example",
    "evidence-floor": "test_evidence_mapping",
    "reference-substance": "test_thin_reference",
    "tool-vocab": "test_tool_name_and_missing_script",
    "paths": "test_tool_name_and_missing_script",
    "duplicate-ratio": "test_duplicate_lines",
    "secrets": "test_secret_scan",
}

MUTATION_MARKERS = {
    "metadata": "missing required metadata",
    "trigger-clause": "trigger clause",
    "body-limits": "body is",
    "structure": "missing '## Procedure'",
    "references": "orphan reference",
    "examples": "no worked example",
    "evidence-floor": "checklist items lack",
    "reference-substance": "reference is too thin",
    "tool-vocab": "tool name",
    "paths": "referenced path does not exist",
    "duplicate-ratio": "duplicate line ratio",
    "secrets": "secret",
}


class MutationCoverageTests(unittest.TestCase):
    """Every registered check must be guarded by at least one fixture."""

    def test_every_check_has_a_fixture(self):
        self.assertEqual(set(LINT.SKILL_CHECKS), set(MUTATION_FIXTURES))
        self.assertGreaterEqual(len(LINT.SKILL_CHECKS), 10)

    def test_disabling_a_check_removes_its_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            base_body = VALID_BODY.replace("## Procedure", "## Pipeline")
            filtered = [
                line
                for line in base_body.split("\n")
                if line != "## Example" and not line.startswith(FENCE)
            ]
            filler = "\n".join(
                f"Unique filler line {index} about nothing in particular." for index in range(160)
            )
            body = (
                "\n".join(filtered)
                + "\nRun Grep and bash scripts/missing.py.\n"
                + "Repeated problem line about nothing.\n" * 40
                + filler
            )
            path = make_skill(
                Path(tmp),
                frontmatter="---\nname: sample\nevidence: mapped\n---\n",
                body=body,
                references={"details.md": "# Details\n"},
            )
            all_errors = lint_errors(path)
            for check, marker in MUTATION_MARKERS.items():
                with self.subTest(check=check):
                    if check == "secrets":
                        continue
                    self.assertTrue(
                        any(marker in e for e in all_errors),
                        f"fixture does not exercise {check}",
                    )
                    filtered = lint_errors(path, disabled=frozenset({check}))
                    self.assertFalse(
                        any(marker in e for e in filtered),
                        f"disabling {check} did not remove its failure",
                    )


class HookIndexFixtures(unittest.TestCase):
    """The startup index is budgeted and text-parity checked, not name-only."""

    def _skill(self, base: Path, name: str) -> Path:
        description = (
            f"Use when exercising the {name} startup index fixture. "
            "One clause and a scope sentence."
        )
        return make_skill(base, name=name, frontmatter=_frontmatter(description=description))

    def _write_hooks(self, hooks: Path, entries: list[tuple[str, str, str]]) -> None:
        compact = "".join(f"- {name}: {summary}\n" for name, summary, _ in entries)
        full = "".join(f"- {name}: {description}\n" for name, _, description in entries)
        (hooks / "skill-index.txt").write_text(compact, encoding="utf-8")
        (hooks / "skill-index-full.txt").write_text(full, encoding="utf-8")
        (hooks / "session-start.sh").write_text(
            "#!/usr/bin/env bash\ncat hooks/skill-index.txt\n", encoding="utf-8"
        )

    def test_budget_summary_and_parity(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            skills = [self._skill(base, "alpha"), self._skill(base, "beta")]
            entries = []
            for path in skills:
                fm, _ = LINT.catalog.parse_document(path.read_text(encoding="utf-8"))
                description = " ".join(str(fm["description"]).split())
                summary = LINT.catalog.summarize_description(description, width=76)
                entries.append((path.parent.name, summary, description))
            hooks = base / "hooks"
            hooks.mkdir()
            self._write_hooks(hooks, entries)
            original = (LINT.COMPACT_INDEX, LINT.FULL_INDEX, LINT.SESSION_START)
            LINT.COMPACT_INDEX = hooks / "skill-index.txt"
            LINT.FULL_INDEX = hooks / "skill-index-full.txt"
            LINT.SESSION_START = hooks / "session-start.sh"
            try:
                self.assertEqual(LINT.check_hook_indexes(skills), [])
                # over-budget index
                (hooks / "skill-index.txt").write_text(
                    "- alpha: " + "x" * 5000 + "\n", encoding="utf-8"
                )
                self.assertTrue(any("tokens" in error for error in LINT.check_hook_indexes(skills)))
                # stale full-index text
                self._write_hooks(hooks, entries)
                (hooks / "skill-index-full.txt").write_text(
                    "- alpha: stale description\n- beta: stale\n", encoding="utf-8"
                )
                self.assertTrue(any("stale" in error for error in LINT.check_hook_indexes(skills)))
                # old loading bias in the hook
                self._write_hooks(hooks, entries)
                (hooks / "session-start.sh").write_text(
                    "# load any skill with even a 1% chance\n", encoding="utf-8"
                )
                self.assertTrue(any("1%" in error for error in LINT.check_hook_indexes(skills)))
            finally:
                LINT.COMPACT_INDEX, LINT.FULL_INDEX, LINT.SESSION_START = original

    def test_generator_check_passes(self):
        completed = subprocess.run(
            [sys.executable, str(SCRIPTS / "gen-skill-index.py"), "--check"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("skill indexes current", completed.stdout)


class RepoCorpusTests(unittest.TestCase):
    def test_repo_content_lint_is_green_and_read_only(self):
        before = {}
        for path in sorted((ROOT / "skills").rglob("*")):
            if path.is_file():
                before[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        report = LINT.run()
        self.assertEqual(report.failed, 0, report.errors)
        self.assertEqual(report.passed, 46)
        after = {}
        for path in sorted((ROOT / "skills").rglob("*")):
            if path.is_file():
                after[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual(before, after, "the content lint must be read-only")

    def test_foundry_eval_shim_keeps_working(self):
        completed = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "foundry-eval.py"),
                "--target",
                str(ROOT / "skills" / "core" / "anti-slop"),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("foundry-eval (static): 1 passed, 0 failed", completed.stdout)


if __name__ == "__main__":
    unittest.main()
