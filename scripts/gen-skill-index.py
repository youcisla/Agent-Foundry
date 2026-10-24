"""Generate the compact SessionStart skill index (~<=1000 tokens).

Run after editing skills:  python scripts/gen-skill-index.py
Full reference index:     python scripts/gen-skill-index.py --full
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent_foundry.indexer import parse_frontmatter, summarize_description  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--full",
        action="store_true",
        help="also write hooks/skill-index-full.txt with complete descriptions",
    )
    args = parser.parse_args()

    compact: list[str] = []
    full: list[str] = []
    for path in sorted((ROOT / "skills").rglob("SKILL.md")):
        fm = parse_frontmatter(path.read_text(encoding="utf-8")) or {}
        name = path.parent.name
        desc = " ".join(str(fm.get("description") or "").split())
        compact.append(f"- {name}: {summarize_description(desc)}")
        full.append(f"- {name}: {desc}")

    out = ROOT / "hooks" / "skill-index.txt"
    out.write_text("\n".join(compact) + "\n", encoding="utf-8")
    print(f"wrote {out} ({len(compact)} skills, ~{len(' '.join(compact)) // 4} tokens)")

    if args.full:
        full_out = ROOT / "hooks" / "skill-index-full.txt"
        full_out.write_text("\n".join(full) + "\n", encoding="utf-8")
        print(f"wrote {full_out} ({len(full)} skills, ~{len(' '.join(full)) // 4} tokens)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
