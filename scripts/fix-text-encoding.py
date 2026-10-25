#!/usr/bin/env python3
"""Detect and repair legacy mojibake in tracked text files.

Usage:
  python scripts/fix-text-encoding.py --check
  python scripts/fix-text-encoding.py --write
  python scripts/fix-text-encoding.py --write --include-private

Generated files are skipped; regenerate them from repaired sources instead.
"""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEXT_SUFFIXES = {
    ".md",
    ".html",
    ".js",
    ".css",
    ".py",
    ".json",
    ".txt",
    ".sh",
    ".toml",
    ".yml",
    ".yaml",
    ".mjs",
    ".cjs",
    ".ps1",
    ".bat",
    ".mdc",
}
SKIP_DIRS = {
    ".git/",
    ".venv/",
    "node_modules/",
    "dist/",
    "build/",
    "__pycache__/",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ruff_cache/",
    ".impeccable/",
    "graphify-out/",
    "plans/",
    "docs/research/",
}
GENERATED = {
    "hooks/skill-index.txt",
    "hooks/skill-index-full.txt",
    "web/site-data.js",
    "web/data.json",
    "web/file-content.js",
    "web/file-tree.js",
    "web/graph-data.js",
    "web/graph-stats.js",
    "web/install-data.js",
    "web/skill-deps.js",
    "web/graph-rf.json",
}
SUSPICIOUS = set("ÃÂâðï")


def files(include_private: bool) -> list[Path]:
    try:
        raw = subprocess.check_output(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=ROOT,
        ).decode("utf-8")
        names = [name for name in raw.split("\0") if name]
    except (OSError, subprocess.CalledProcessError):
        names = [str(path.relative_to(ROOT)) for path in ROOT.rglob("*")]

    result: list[Path] = []
    for name in names:
        rel = name.replace("\\", "/")
        if not include_private and any(
            rel.startswith(skip) or f"/{skip}" in f"/{rel}" for skip in SKIP_DIRS
        ):
            continue
        if rel in GENERATED:
            continue
        path = ROOT / name
        if path.suffix.lower() not in TEXT_SUFFIXES or not path.is_file():
            continue
        result.append(path)
    return sorted(result)


def repair(text: str) -> str:
    try:
        import ftfy  # type: ignore
    except ImportError:
        ftfy = None
    if ftfy is not None:
        out: list[str] = []
        for line in text.splitlines(keepends=True):
            body = line.rstrip("\r\n")
            ending = line[len(body) :]
            out.append(ftfy.fix_text(body) + ending)
        return "".join(out)
    if not (set(text) & SUSPICIOUS):
        return text
    out: list[str] = []
    for line in text.splitlines(keepends=True):
        if set(line) & SUSPICIOUS:
            try:
                line = line.encode("cp1252").decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
        out.append(line)
    return "".join(out)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--check",
        action="store_true",
        help="report only; exit 1 if any file needs repair",
    )
    parser.add_argument("--write", action="store_true", help="repair files in place")
    parser.add_argument(
        "--include-private", action="store_true", help="include docs/research and plans"
    )
    args = parser.parse_args()
    if not args.check and not args.write:
        parser.error("choose --check or --write")

    changed: list[Path] = []
    for path in files(args.include_private):
        try:
            original = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            continue
        fixed = repair(original)
        if fixed == original:
            continue
        changed.append(path)
        if args.write:
            path.write_bytes(fixed.encode("utf-8"))
            print(f"fixed {path.relative_to(ROOT)}")
        else:
            print(f"needs repair: {path.relative_to(ROOT)}")

    if args.check:
        print(f"{len(changed)} file(s) need repair")
        return 1 if changed else 0
    print(f"{len(changed)} file(s) repaired")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
