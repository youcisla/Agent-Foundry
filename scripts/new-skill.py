#!/usr/bin/env python3
"""Scaffold a skill that passes the content contract.

Creates skills/<category>/<name>/SKILL.md with the required frontmatter and the
three sections the lint enforces (Procedure, Anti-patterns, Verification
Checklist). Then runs the content lint against the new folder.

Drafting stays out of the active roots: --draft writes to
.agent-foundry-drafts/<name>/SKILL.md (gitignored private staging) and prints
the promotion step. A draft is private until a maintainer promotes it.

Usage:
    python scripts/new-skill.py <name> [--category optional] [--title "..."]
    python scripts/new-skill.py <name> --draft
    python scripts/new-skill.py <name> --dry-run
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
DRAFT_ROOT = ROOT / ".agent-foundry-drafts"

TEMPLATE = """---
name: {name}
description: '{description}'
version: 0.1.0
license: MIT
author: {author}
source: local
status: {status}
---

# {title}

{intro}

## When to Use

- {trigger_line}
- When the same situation recurs and a fixed procedure saves time.

## Procedure

1. State the outcome the skill must produce.
2. Collect the minimum evidence the outcome needs; stop when it is enough.
3. Apply the discipline below in one pass; keep the diff or artifact small.
4. Verify against the checklist before declaring completion.

## Example

```text
Request: a request that matches the trigger above.
Without this skill: the model answers from habit and skips verification.
With this skill: state the evidence, apply the procedure, then report the
checklist result. Replace this example with one real, original case.
```

## Anti-patterns

- Skipping the evidence step and guessing the answer.
- Doing more than the request needs and calling it thoroughness.

## Verification Checklist

- [ ] The outcome is demonstrated, not asserted.
- [ ] Every claim in the report is backed by a command result or file reference.
- [ ] Nothing outside the requested scope changed.
"""


def fail(message: str) -> int:
    print(f"new-skill: {message}", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", help="folder name, lowercase words with single hyphens")
    parser.add_argument(
        "--category",
        choices=("core", "optional"),
        default="optional",
        help="install root for a promoted skill (default: optional)",
    )
    parser.add_argument("--title", default=None, help="human title heading")
    parser.add_argument(
        "--trigger", default=None, help="the single 'Use when ...' clause for the description"
    )
    parser.add_argument(
        "--draft",
        action="store_true",
        help="write to the private draft area instead of a skills root",
    )
    parser.add_argument("--dry-run", action="store_true", help="print the plan only")
    parser.add_argument("--force", action="store_true", help="overwrite an existing folder")
    args = parser.parse_args(argv)

    if not NAME_RE.match(args.name):
        return fail(
            f"invalid skill name {args.name!r}: use lowercase words separated by single hyphens"
        )

    if args.draft:
        folder = DRAFT_ROOT / args.name
        status = "draft"
    else:
        folder = ROOT / "skills" / args.category / args.name
        status = "active"

    skill_file = folder / "SKILL.md"
    if skill_file.exists() and not args.force:
        return fail(f"{skill_file.relative_to(ROOT)} already exists (use --force to overwrite)")

    title = args.title or " ".join(word.capitalize() for word in args.name.split("-"))
    trigger = args.trigger or f"Use when the task needs {title.lower()} done deliberately."
    text = TEMPLATE.format(
        name=args.name,
        description=trigger,
        author="Agent Foundry Contributors",
        status=status,
        title=title,
        intro="Describe the discipline this skill applies in one sentence.",
        trigger_line=trigger.removeprefix("Use when ").rstrip("."),
    )

    relative = folder.relative_to(ROOT).as_posix()
    if args.dry_run:
        print(f"would create {relative}/SKILL.md")
        return 0

    folder.mkdir(parents=True, exist_ok=True)
    skill_file.write_text(text, encoding="utf-8")
    print(f"created {relative}/SKILL.md")

    lint = ROOT / "scripts" / "foundry-lint.py"
    if lint.exists():
        result = subprocess.run(
            [sys.executable, str(lint), "--target", str(folder)],
            capture_output=True,
            text=True,
            check=False,
            cwd=ROOT,
        )
        if result.returncode != 0:
            print(result.stdout or result.stderr, file=sys.stderr)
            print(
                "new-skill: scaffold does not pass the content lint; fix the template",
                file=sys.stderr,
            )
            return 1

    if args.draft:
        print(
            "draft is private (.agent-foundry-drafts/ is gitignored). "
            "Promote it with: python scripts/new-skill.py "
            f"{args.name} --category {args.category} --force (after review)"
        )
        print("or move the folder under skills/<category>/ and set status: active.")
    else:
        print("next: python scripts/check.py --contributor")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
