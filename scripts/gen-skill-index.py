"""Generate the two SessionStart skill indexes.

The compact index is what the SessionStart hook injects into context. It has
a hard token budget (covered in the content lint): scan the index first, then
load at most the one or two bodies whose trigger matches the task.

Run after editing skills:  python scripts/gen-skill-index.py
Also write the full index: python scripts/gen-skill-index.py --full
Verify without writing:     python scripts/gen-skill-index.py --check
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent_foundry import catalog

# Kept in sync with scripts/foundry-lint.py LIMITS (asserted by the lint).
SUMMARY_WIDTH = 76
PER_DESCRIPTION_MAX_CHARS = 76
COMPACT_MAX_TOKENS = 1000

COMPACT_PATH = ROOT / "hooks" / "skill-index.txt"
FULL_PATH = ROOT / "hooks" / "skill-index-full.txt"


def token_estimate(text: str) -> int:
    """Conservative context estimate: one token per four characters, rounded up."""
    return math.ceil(len(text.encode("utf-8")) / 4)


def render() -> tuple[str, str]:
    compact: list[str] = []
    full: list[str] = []
    for entry in catalog.iter_skills(ROOT / "skills", repo_root=ROOT):
        name = entry.path.parent.name
        description = " ".join(str(entry.frontmatter.get("description") or "").split())
        summary = catalog.summarize_description(description, width=SUMMARY_WIDTH)
        if len(summary) > PER_DESCRIPTION_MAX_CHARS:
            raise SystemExit(f"description summary too long for {name}: {len(summary)} chars")
        compact.append(f"- {name}: {summary}")
        full.append(f"- {name}: {description}")
    return "\n".join(compact) + "\n", "\n".join(full) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--full",
        action="store_true",
        help="also write hooks/skill-index-full.txt with complete descriptions",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the tracked indexes match the skills, without writing",
    )
    args = parser.parse_args()

    compact_text, full_text = render()
    tokens = token_estimate(compact_text)
    if tokens > COMPACT_MAX_TOKENS:
        raise SystemExit(
            f"compact index is ~{tokens} tokens (max {COMPACT_MAX_TOKENS}); "
            "shorten descriptions or lower SUMMARY_WIDTH"
        )

    if args.check:
        stale = []
        if not COMPACT_PATH.is_file() or COMPACT_PATH.read_text(encoding="utf-8") != compact_text:
            stale.append(str(COMPACT_PATH.relative_to(ROOT)))
        if not FULL_PATH.is_file() or FULL_PATH.read_text(encoding="utf-8") != full_text:
            stale.append(str(FULL_PATH.relative_to(ROOT)))
        if stale:
            print("stale skill index: " + ", ".join(stale), file=sys.stderr)
            print("run: python scripts/gen-skill-index.py --full", file=sys.stderr)
            return 1
        print(f"skill indexes current ({tokens} compact tokens)")
        return 0

    COMPACT_PATH.parent.mkdir(parents=True, exist_ok=True)
    COMPACT_PATH.write_text(compact_text, encoding="utf-8", newline="\n")
    print(
        f"wrote {COMPACT_PATH} ({compact_text.count(chr(10))} skills, "
        f"~{tokens} tokens <= {COMPACT_MAX_TOKENS})"
    )
    if args.full:
        FULL_PATH.write_text(full_text, encoding="utf-8", newline="\n")
        print(f"wrote {FULL_PATH} (full descriptions, parity-checked by the lint)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
