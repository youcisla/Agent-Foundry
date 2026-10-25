"""Contract tests for scripts/check-package.py (npm installer payload).

These tests deliberately avoid the `tmp_path` fixture: the confined Windows host
used for Round 2 cannot remove a stale pytest basetemp, so each test creates its
own throwaway tree via the conftest-patched `tempfile.mkdtemp`.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parent.parent / "scripts" / "check-package.py"


def load_checker():
    spec = importlib.util.spec_from_file_location("check_package", CHECK)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


checker = load_checker()

BASE_FILES = [
    "skills",
    "agents",
    "AGENTS.md",
    "docs/harness-compatibility.md",
    "CHANGELOG.md",
    "LICENSES.md",
    "SECURITY.md",
    "AUTHORSHIP.md",
    "scripts/install.js",
    "scripts/install.sh",
    "scripts/install.bat",
    "scripts/install.ps1",
    "!**/__pycache__/**",
    "!**/*.pyc",
    "!skills/index.json",
]


@pytest.fixture()
def workdir():
    base = Path(tempfile.mkdtemp(prefix="af-pkgcheck-"))
    try:
        yield base / "pkg"
    finally:
        shutil.rmtree(base, ignore_errors=True)


def write_minimal_checkout(root: Path, files: list[str] | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    manifest = {"name": "fixture", "version": "0.0.0", "files": files or BASE_FILES}
    (root / "package.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / "README.md").write_text("fixture\n", encoding="utf-8")
    (root / "LICENSE").write_text("MIT\n", encoding="utf-8")
    for rel in checker.REQUIRED_EXACT:
        if rel in ("package.json", "README.md", "LICENSE"):
            continue
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{rel}\n", encoding="utf-8")
    for index in range(checker.REQUIRED_CONTENT_MIN["skills"]):
        path = root / "skills" / f"skill-{index:02d}" / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("---\nname: fixture\n---\n", encoding="utf-8")
    for index in range(checker.REQUIRED_CONTENT_MIN["agents"]):
        path = root / "agents" / f"agent-{index}" / "AGENT.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("agent\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    return root


def problems_for(root: Path) -> list[str]:
    return checker.find_violations(checker.walk_payload(root), checker.tracked_paths(root))


def test_valid_fixture_passes(workdir: Path):
    root = write_minimal_checkout(workdir)
    payload = checker.walk_payload(root)
    assert payload, "walker produced an empty payload"
    assert problems_for(root) == []


def test_forbidden_python_sources_fail(workdir: Path):
    root = write_minimal_checkout(workdir)
    (root / "agent_foundry").mkdir()
    (root / "agent_foundry" / "cli.py").write_text("print('x')\n", encoding="utf-8")
    manifest = json.loads((root / "package.json").read_text(encoding="utf-8"))
    manifest["files"] = [*BASE_FILES, "agent_foundry"]
    (root / "package.json").write_text(json.dumps(manifest), encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    assert any("agent_foundry/" in problem for problem in problems_for(root))


def test_generated_index_and_pyc_fail_when_tracked(workdir: Path):
    root = write_minimal_checkout(workdir)
    (root / "skills" / "index.json").write_text("{}\n", encoding="utf-8")
    cache = root / "skills" / "skill-00" / "__pycache__"
    cache.mkdir()
    (cache / "x.pyc").write_bytes(b"pyc")
    subprocess.run(["git", "add", "-A", "-f"], cwd=root, check=True)
    problems = problems_for(root)
    assert any("skills/index.json" in problem for problem in problems)
    assert any("__pycache__" in problem or ".pyc" in problem for problem in problems)
    assert any("Git-tracked" in problem for problem in problems)


def test_missing_required_file_fails(workdir: Path):
    root = write_minimal_checkout(workdir)
    (root / "CHANGELOG.md").unlink()
    subprocess.run(["git", "add", "-A", "-f"], cwd=root, check=True)
    assert any("CHANGELOG.md" in problem for problem in problems_for(root))


def test_untracked_files_never_enter_payload(workdir: Path):
    root = write_minimal_checkout(workdir)
    (root / "skills" / "skill-00" / "local-note.md").write_text("local\n", encoding="utf-8")
    payload = dict(checker.walk_payload(root))
    assert "skills/skill-00/local-note.md" not in payload


def test_budget_is_enforced(workdir: Path, monkeypatch: pytest.MonkeyPatch):
    root = write_minimal_checkout(workdir)
    payload = checker.walk_payload(root)
    monkeypatch.setattr(checker, "MAX_FILES", 5)
    monkeypatch.setattr(checker, "MAX_BYTES", 10)
    problems = checker.find_violations(payload, checker.tracked_paths(root))
    assert any("files, budget is" in problem for problem in problems)
    assert any("bytes, budget is" in problem for problem in problems)


def test_cli_exit_code_and_json(workdir: Path, capsys: pytest.CaptureFixture[str]):
    root = write_minimal_checkout(workdir)
    assert checker.main(["--root", str(root), "--walker", "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["ok"] is True
    assert summary["mode"] == "walker"
    assert summary["files"] >= 50
