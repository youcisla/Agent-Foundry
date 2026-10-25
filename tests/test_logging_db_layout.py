"""N32: layout contract for the decomposed logging_db package.

The historical monolithic agent_foundry/logging_db.py module is now a package
whose __init__ re-exports the same names. These tests pin what a mechanical
split can silently break:

* the public import surface (every previously importable name still resolves),
* the size guideline (no module above 600 lines without a recorded exception),
* import boundaries (no cycles between submodules, and no submodule imports a
  sibling's private helpers).
"""

from __future__ import annotations

import ast
import subprocess
import sys
import unittest
from pathlib import Path

import agent_foundry.logging_db as logging_db

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "agent_foundry" / "logging_db"

#: One file larger than this must be listed in SIZE_EXCEPTIONS with a reason.
SIZE_GUIDELINE = 600

#: module name -> reason it is allowed to exceed SIZE_GUIDELINE.
SIZE_EXCEPTIONS: dict[str, str] = {}

#: Modules the split is expected to provide (extra modules are allowed).
REQUIRED_MODULES = frozenset(
    {
        "connections",
        "executions",
        "learning",
        "migrations",
        "retention",
        "schema",
        "sessions",
    }
)

#: Every top-level name importable from the pre-split module.
PUBLIC_NAMES = frozenset(
    {
        "ENGRAM_HEADS",
        "ENGRAM_N",
        "ENGRAM_STOPWORDS",
        "MIGRATIONS",
        "SCHEMA",
        "SCHEMA_VERSION",
        "_connect",
        "_gate_score",
        "_is_legacy_single_head",
        "_jsonable",
        "_legacy_hash",
        "_match_count",
        "_ngram_hash",
        "_ngram_hashes",
        "_ngram_tokens",
        "_normalize_text",
        "_overlap",
        "_prune_spill",
        "_set_version",
        "_stored_version",
        "approve_instinct",
        "claim_loop_session",
        "claim_request",
        "cluster_instincts",
        "commit_loop_turn",
        "complete_request",
        "count_executions",
        "create_loop_session",
        "current_project_id",
        "engram_lookup",
        "explain_instinct",
        "finish_attempt",
        "get_execution",
        "get_execution_accounting",
        "get_loop_session",
        "get_model_success_counts",
        "get_request",
        "get_skill_weights",
        "get_stats",
        "init_db",
        "learn",
        "learn_scoped",
        "list_executions",
        "list_instincts",
        "log_execution",
        "log_observation",
        "log_policy_decision",
        "prune_db",
        "release_loop_claim",
        "repair_stale_sessions",
        "set_feedback",
        "start_attempt",
        "update_execution_judge",
        "update_loop_session",
        "update_skill_weights",
        "write_proposals",
    }
)

SUBMODULES = tuple(sorted(path.stem for path in PACKAGE.glob("*.py") if path.stem != "__init__"))


def _relative_imports(path: Path) -> dict[str, set[str]]:
    """Sibling modules imported by path (package-relative, level 1)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imports: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module:
            imports.setdefault(node.module, set()).update(alias.name for alias in node.names)
    return imports


def _find_cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    cycles: list[list[str]] = []
    visited: set[str] = set()
    visiting: set[str] = set()
    stack: list[str] = []

    def visit(node: str) -> None:
        visiting.add(node)
        stack.append(node)
        for neighbour in sorted(graph.get(node, ())):
            if neighbour in visiting:
                start = stack.index(neighbour)
                cycles.append([*stack[start:], neighbour])
            elif neighbour not in visited:
                visit(neighbour)
        stack.pop()
        visiting.discard(node)
        visited.add(node)

    for node in sorted(graph):
        if node not in visited:
            visit(node)
    return cycles


class PackageLayoutTests(unittest.TestCase):
    def test_package_resolves_and_old_module_is_gone(self):
        self.assertEqual(Path(logging_db.__file__).name, "__init__.py")
        old_module = ROOT / "agent_foundry" / "logging_db.py"
        self.assertFalse(
            old_module.exists(),
            "agent_foundry/logging_db.py reappeared next to the package; keep one "
            "implementation only (the package wins the import anyway)",
        )

    def test_expected_modules_exist(self):
        missing = sorted(REQUIRED_MODULES.difference(SUBMODULES))
        self.assertEqual(missing, [], f"missing split modules: {missing}")

    def test_public_import_surface_is_unchanged(self):
        missing = sorted(name for name in PUBLIC_NAMES if not hasattr(logging_db, name))
        self.assertEqual(missing, [], f"names dropped from the public surface: {missing}")
        self.assertEqual(set(logging_db.__all__), set(PUBLIC_NAMES))
        imported: dict[str, object] = {}
        statement = "from agent_foundry.logging_db import " + ", ".join(sorted(PUBLIC_NAMES))
        exec(statement, imported)
        absent = sorted(name for name in PUBLIC_NAMES if name not in imported)
        self.assertEqual(absent, [], f"from-import failed for: {absent}")

    def test_schema_constants_are_reexported(self):
        self.assertIsInstance(logging_db.SCHEMA_VERSION, int)
        self.assertIsInstance(logging_db.SCHEMA, str)
        self.assertIsInstance(logging_db.MIGRATIONS, list)
        self.assertTrue(logging_db.SCHEMA.strip())
        self.assertTrue(logging_db.MIGRATIONS)
        for version, sql in logging_db.MIGRATIONS:
            self.assertIsInstance(version, int)
            self.assertIsInstance(sql, str)
        versions = [version for version, _ in logging_db.MIGRATIONS]
        self.assertEqual(
            versions, sorted(versions), "MIGRATIONS must stay an ordered, append-only list"
        )


class SizeGuidelineTests(unittest.TestCase):
    def test_no_module_exceeds_size_guideline(self):
        unknown_exceptions = sorted(set(SIZE_EXCEPTIONS).difference(SUBMODULES))
        self.assertEqual(unknown_exceptions, [], f"stale size exceptions: {unknown_exceptions}")
        offenders = []
        for path in sorted(PACKAGE.glob("*.py")):
            lines = len(path.read_text(encoding="utf-8").splitlines())
            if lines > SIZE_GUIDELINE and path.stem not in SIZE_EXCEPTIONS:
                offenders.append(f"{path.name} ({lines} lines)")
        self.assertEqual(
            offenders,
            [],
            f"module(s) above the {SIZE_GUIDELINE}-line guideline without a documented "
            f"exception in SIZE_EXCEPTIONS: {', '.join(offenders)}",
        )


class ImportBoundaryTests(unittest.TestCase):
    def test_no_circular_imports_between_submodules(self):
        graph = {module: set() for module in SUBMODULES}
        for module in SUBMODULES:
            for imported in _relative_imports(PACKAGE / f"{module}.py"):
                if imported in graph:
                    graph[module].add(imported)
        cycles = _find_cycles(graph)
        self.assertEqual(cycles, [], f"circular imports: {cycles}")

    def test_no_submodule_imports_a_sibling_private_helper(self):
        violations = []
        for module in SUBMODULES:
            for imported, names in _relative_imports(PACKAGE / f"{module}.py").items():
                if imported not in SUBMODULES or imported == module:
                    continue
                for name in sorted(names):
                    if name.startswith("_") and not name.startswith("__"):
                        violations.append(f"{module}.py imports {name} from .{imported}")
        self.assertEqual(violations, [], "private sibling imports: " + "; ".join(violations))

    def test_every_submodule_imports_in_a_fresh_interpreter(self):
        probe = "\n".join(f"import agent_foundry.logging_db.{module}" for module in SUBMODULES)
        completed = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)


if __name__ == "__main__":
    unittest.main()
