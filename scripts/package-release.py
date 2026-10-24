#!/usr/bin/env python3
"""Build the release archives and checksums.

Outputs, under dist/release/:
  agent-foundry-core-skills.zip
  agent-foundry-optional-skills.zip
  agent-foundry-agents.zip
  SHA256SUMS

Each skill archive puts <skill>/SKILL.md at the archive root so the result can
be copied into a harness skills directory as direct children. The agents
archive does the same for agent folders.
"""

from __future__ import annotations

import argparse
import hashlib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "dist" / "release"
SKIP_PARTS = {"__pycache__", ".pytest_cache"}


def iter_files(root: Path):
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if any(part in SKIP_PARTS for part in path.parts):
            continue
        if path.suffix == ".pyc":
            continue
        yield path


def add_skill_tree(zf: zipfile.ZipFile, source: Path, archive_root: Path) -> int:
    count = 0
    for skill_dir in sorted(source.iterdir()):
        skill_md = skill_dir / "SKILL.md"
        if not skill_dir.is_dir() or not skill_md.is_file():
            continue
        for path in iter_files(skill_dir):
            zf.write(path, archive_root / skill_dir.name / path.relative_to(skill_dir))
        count += 1
    return count


def add_agent_tree(zf: zipfile.ZipFile, source: Path, archive_root: Path) -> int:
    count = 0
    for agent_dir in sorted(source.iterdir()):
        agent_md = agent_dir / "AGENT.md"
        if not agent_dir.is_dir() or not agent_md.is_file():
            continue
        for path in iter_files(agent_dir):
            zf.write(path, archive_root / agent_dir.name / path.relative_to(agent_dir))
        count += 1
    return count


def write_zip(path: Path, source: Path, kind: str) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if kind == "agents":
            count = add_agent_tree(zf, source, Path())
        else:
            count = add_skill_tree(zf, source, Path())
        if (ROOT / "LICENSE").is_file():
            zf.write(ROOT / "LICENSE", "LICENSE")
    if count == 0:
        raise SystemExit(f"no entries found under {source}")
    return count


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    targets = [
        ("agent-foundry-core-skills.zip", ROOT / "skills" / "core", "skills"),
        ("agent-foundry-optional-skills.zip", ROOT / "skills" / "optional", "skills"),
        ("agent-foundry-agents.zip", ROOT / "agents", "agents"),
    ]

    sums: list[str] = []
    for name, source, kind in targets:
        path = args.out / name
        count = write_zip(path, source, kind)
        sums.append(f"{sha256(path)}  {name}")
        print(f"{name}: {count} entries, {path.stat().st_size} bytes")

    sums_path = args.out / "SHA256SUMS"
    sums_path.write_text("\n".join(sums) + "\n", encoding="utf-8")
    print(f"SHA256SUMS: {sums_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
