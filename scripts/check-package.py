#!/usr/bin/env python3
"""Verify the npm tarball contract for the installer package.

The npm package is an *installer distribution*: it ships the Node installer,
the skill/agent content it installs, the adapter assets the installer reads,
and user-facing legal/docs files. It must not ship the Python runtime, the
generated skill index, or maintainer-only material.

Two modes:

* default  -- try `npm pack --dry-run --json` (the real price of entry) and
              fall back to a deterministic walk of the `files` whitelist over
              Git-tracked paths when npm is unavailable (offline local check).
* --require-npm -- fail instead of falling back; CI uses this.

The tracked-only rule is the reproducibility guarantee: a file that is not
tracked cannot appear in a clean-checkout tarball, and a generated file that
is tracked would be caught by the forbidden-path rules below.

Usage:
    python scripts/check-package.py
    python scripts/check-package.py --require-npm
    python scripts/check-package.py --json
    python scripts/check-package.py --root <checkout>
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Budget for the installer payload after the deliberate-contract change.
MAX_FILES = 110
MAX_BYTES = 300 * 1024

REQUIRED_EXACT = (
    "package.json",
    "README.md",
    "LICENSE",
    "AGENTS.md",
    "CHANGELOG.md",
    "LICENSES.md",
    "SECURITY.md",
    "AUTHORSHIP.md",
    "docs/harness-compatibility.md",
    "scripts/install.js",
    "scripts/install.sh",
    "scripts/install.bat",
    "scripts/install.ps1",
)

# Directory -> minimum number of required marker files inside it.
REQUIRED_CONTENT = {
    "skills": "SKILL.md",
    "agents": "AGENT.md",
}
REQUIRED_CONTENT_MIN = {
    "skills": 41,
    "agents": 3,
}

FORBIDDEN_PREFIXES = (
    "agent_foundry/",
    "plans/",
    "docs/research/",
    "catalog/",
    "graphify-out/",
    "dist/",
    "build/",
    ".venv/",
    ".uvcache/",
    "node_modules/",
    ".git/",
)

FORBIDDEN_EXACT = {
    "skills/index.json",
    "uv.lock",
}

# Always present in an npm tarball regardless of the files whitelist.
ALWAYS_INCLUDED = ("package.json", "README.md", "LICENSE")


def run_git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def tracked_paths(root: Path) -> set[str]:
    result = run_git(root, "ls-files", "-z")
    if result.returncode != 0:
        raise SystemExit(f"check-package: git ls-files failed: {result.stderr.strip()}")
    return {entry for entry in result.stdout.split("\0") if entry}


def load_files(root: Path) -> tuple[list[str], list[str]]:
    manifest = json.loads((root / "package.json").read_text(encoding="utf-8"))
    entries = manifest.get("files")
    if not isinstance(entries, list) or not entries:
        raise SystemExit("check-package: package.json has no files whitelist")
    include: list[str] = []
    exclude: list[str] = []
    for entry in entries:
        if not isinstance(entry, str) or not entry:
            raise SystemExit(f"check-package: invalid files entry: {entry!r}")
        (exclude if entry.startswith("!") else include).append(entry.lstrip("!"))
    bins = manifest.get("bin") or {}
    for target in [manifest.get("main"), *bins.values()]:
        if isinstance(target, str) and target not in include:
            include.append(target)
    return include, exclude


def matches_exclude(rel: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(rel, pattern) for pattern in patterns)


def walk_payload(root: Path) -> list[tuple[str, int]]:
    """Deterministic payload: files whitelist applied to tracked paths only."""
    include, exclude = load_files(root)
    tracked = tracked_paths(root)
    selected: dict[str, int] = {}
    for entry in include:
        entry_path = (root / entry).resolve()
        if entry_path.is_dir():
            prefix = entry.rstrip("/") + "/"
            for rel in tracked:
                if (rel.startswith(prefix) or rel == entry) and not matches_exclude(rel, exclude):
                    selected[rel] = (root / rel).stat().st_size
        elif entry_path.is_file() or entry in tracked:
            if not matches_exclude(entry, exclude):
                selected[entry] = entry_path.stat().st_size
    for rel in ALWAYS_INCLUDED:
        if rel in tracked:
            selected.setdefault(rel, (root / rel).stat().st_size)
    return sorted(selected.items())


def npm_payload(root: Path) -> tuple[list[tuple[str, int]], str]:
    """Ask npm what it would pack. Raises RuntimeError when unavailable."""
    npm = shutil.which("npm")
    if npm is None:
        raise RuntimeError("npm not found on PATH")
    command = [npm, "pack", "--dry-run", "--json", "--ignore-scripts"]
    if os.name == "nt" and npm.lower().endswith((".cmd", ".bat")):
        # Windows batch shims need a shell to launch from Python.
        command = [os.environ.get("COMSPEC", "cmd.exe"), "/c", *command]
    try:
        result = subprocess.run(
            command,
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
            timeout=180,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"npm not runnable: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise RuntimeError(detail[-1] if detail else f"exit {result.returncode}")
    # npm may print warnings before the JSON document; take the last JSON block.
    text = result.stdout.strip()
    start = text.find("[")
    if start < 0:
        raise RuntimeError("npm pack produced no JSON")
    try:
        data = json.loads(text[start:])
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"npm pack JSON unreadable: {exc}") from exc
    if not isinstance(data, list) or not data or "files" not in data[0]:
        raise RuntimeError("npm pack JSON has no files list")
    files = [(item["path"], int(item.get("size", 0))) for item in data[0]["files"]]
    return sorted(files), data[0].get("filename", "<unknown>")


def find_violations(payload: list[tuple[str, int]], tracked: set[str]) -> list[str]:
    problems: list[str] = []
    names = {rel for rel, _ in payload}
    for rel in sorted(tracked):
        if rel in FORBIDDEN_EXACT or rel.endswith((".pyc", ".pyo")) or "__pycache__" in rel:
            problems.append(f"generated/compiled file is Git-tracked: {rel}")
    for rel, _ in payload:
        for prefix in FORBIDDEN_PREFIXES:
            if rel.startswith(prefix):
                problems.append(f"forbidden prefix {prefix!r} in payload: {rel}")
        if rel in FORBIDDEN_EXACT:
            problems.append(f"forbidden generated/lock file in payload: {rel}")
        if rel.endswith(".pyc") or "__pycache__" in rel or rel.endswith(".pyo"):
            problems.append(f"compiled Python artifact in payload: {rel}")
        if rel not in tracked:
            problems.append(f"packed file is not Git-tracked (not reproducible): {rel}")
    for rel in REQUIRED_EXACT:
        if rel not in names:
            problems.append(f"required file missing from payload: {rel}")
    for directory, marker in REQUIRED_CONTENT.items():
        markers = [
            rel for rel in names if rel.startswith(directory + "/") and rel.endswith("/" + marker)
        ]
        minimum = REQUIRED_CONTENT_MIN[directory]
        if len(markers) != minimum:
            problems.append(
                f"{directory}: expected {minimum} {marker} entries, found {len(markers)}"
            )
    total_bytes = sum(size for _, size in payload)
    if len(payload) > MAX_FILES:
        problems.append(f"payload has {len(payload)} files, budget is {MAX_FILES}")
    if total_bytes > MAX_BYTES:
        problems.append(f"payload is {total_bytes} bytes, budget is {MAX_BYTES}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument(
        "--require-npm", action="store_true", help="fail if npm pack cannot run (CI mode)"
    )
    parser.add_argument(
        "--walker", action="store_true", help="skip npm and use the deterministic tracked-file walk"
    )
    parser.add_argument("--json", action="store_true", help="machine-readable summary")
    args = parser.parse_args(argv)

    root = args.root.resolve()
    tracked = tracked_paths(root)
    walker = walk_payload(root)
    mode = "walker"
    payload = walker
    note = "deterministic tracked-file walk of the files whitelist"
    try:
        if args.walker:
            raise RuntimeError("walker mode requested")
        npm_files, filename = npm_payload(root)
    except RuntimeError as exc:
        if args.require_npm:
            print(f"check-package: FAIL npm pack unavailable: {exc}", file=sys.stderr)
            return 1
        note = f"npm pack unavailable ({exc}); used the tracked-file walker"
        print(f"check-package: skip npm pack: {exc}", file=sys.stderr)
    else:
        mode = "npm"
        payload = npm_files
        note = f"npm pack --dry-run {filename}"
        if npm_files != walker:
            walker_names = {rel for rel, _ in walker}
            npm_names = {rel for rel, _ in npm_files}
            print(
                "check-package: WARNING npm and walker disagree; "
                f"npm-only={sorted(npm_names - walker_names)[:5]} "
                f"walker-only={sorted(walker_names - npm_names)[:5]}",
                file=sys.stderr,
            )

    problems = find_violations(payload, tracked)
    summary = {
        "mode": mode,
        "note": note,
        "files": len(payload),
        "bytes": sum(size for _, size in payload),
        "max_files": MAX_FILES,
        "max_bytes": MAX_BYTES,
        "problems": problems,
        "ok": not problems,
    }
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        for rel, size in payload:
            print(f"  {size:>8}  {rel}")
        print(
            f"\ncheck-package: {summary['files']} files, {summary['bytes']} bytes "
            f"(budget {MAX_FILES} files / {MAX_BYTES} bytes); mode={mode}"
        )
        for problem in problems:
            print(f"  FAIL {problem}", file=sys.stderr)
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
