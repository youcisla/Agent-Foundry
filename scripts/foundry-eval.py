#!/usr/bin/env python3
"""
foundry-eval.py - Static quality evaluation for the Agent Foundry catalog.

This replaces/extends scripts/validate.sh. It runs in <2s, costs nothing,
and enforces the portability + action-verb rules documented in
docs/authoring.md.

Checks (all static; no LLM call):

  - Description contains exactly one trigger phrase.
  - Description length is 50-500 chars (sane bound).
  - Body is within the repository's house target: <=150 lines AND <=8 KB.
    This is a project convention, not a harness hard cap.
  - Body does NOT mention tool names (Read, Grep, Edit, Write, TodoWrite, Task).
    Skipped if --allow-tool-vocab is set (for transition period).
  - Anti-patterns section has at least 2 entries.
  - Verification checklist has at least 2 items (warning if absent).
  - Has references/ subdir, OR body is <=80 lines.
  - Skill name is lowercase-kebab-case, matches its folder, and uses single
    hyphens only.
  - Required metadata: name, description, version, author, license, status,
    source. status is active|draft|deprecated; source is local|bundled|external.
  - Referenced scripts/ and skills/ paths with .py/.sh suffixes exist.
  - No duplicate skill names in the catalog.
  - Agent names are plugin-scoped (af-*) and not built-in Codex names.

Exit codes:
  0  - all checks pass
  1  - one or more checks failed
  2  - invalid arguments or a --target that matches nothing

Usage:
  ./scripts/foundry-eval.py                     # all skills and agents
  ./scripts/foundry-eval.py --allow-tool-vocab  # skip the tool-name check
  ./scripts/foundry-eval.py --target skills/core/specific-skill/SKILL.md
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = REPO_ROOT / "skills"
AGENTS_DIR = REPO_ROOT / "agents"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

WARNINGS: list[str] = []
DUPLICATE_LINE_LIMIT = 0.15
STATUS_VALUES = {"active", "draft", "deprecated"}
SOURCE_VALUES = {"local", "bundled", "external"}
REQUIRED_METADATA = (
    "name", "description", "version", "author", "license", "status", "source",
)


def duplicate_line_ratio(body: str) -> float:
    lines = [line.strip() for line in body.splitlines() if len(line.strip()) >= 20]
    if not lines:
        return 0.0
    return 1.0 - (len(set(lines)) / len(lines))


def secret_errors(body: str) -> list[str]:
    try:
        from agent_foundry.policy import scan_text
    except Exception as exc:  # noqa: BLE001 - gate must explain a broken import
        return [f"  - secret scan unavailable: {exc}"]
    return [
        f"  - secret scan matched {decision.rule_id}"
        for decision in scan_text(body, "outbound")
        if decision.decision == "deny"
    ]


def stale_year_warnings(path: Path, body: str) -> None:
    current = datetime.now(timezone.utc).year
    for year in sorted({int(y) for y in re.findall(r"\b(20\d{2})\b", body)}):
        if year < current - 1:
            WARNINGS.append(f"WARN {path}: year literal {year} looks stale")


TOOL_VOCAB = ["Read", "Grep", "Edit", "Write", "TodoWrite", "Task"]
BUILTIN_AGENT_NAMES = {"default", "worker", "explorer", "general-purpose", "statusline-setup"}

# Trigger phrase patterns accepted in the description.
# The skill must signal when to fire; the exact wording is flexible.
TRIGGER_PATTERN = re.compile(
    r"(use|apply)\s+(proactively\s+)?(when|on|before|after|during|for|at|while|until)\b",
    re.IGNORECASE,
)

# Referenced command paths. The lookbehind ignores nested paths such as
# "skills/x/scripts/y.py" only when the match starts after a slash, so a
# root-relative "scripts/y.py" and "./scripts/y.py" are both checked.
PATH_REF = re.compile(
    r"(?<![\w./-])(?:\./)?((?:scripts|skills)/[A-Za-z0-9_./-]+\.(?:py|sh))"
)


def parse_frontmatter(path):
    """Read file, return (frontmatter_dict, body).

    Handles multi-line descriptions (yaml folded style with continuation
    lines indented under the key) and inline quotes.
    """
    text = path.read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---\n?(.*)", text, re.DOTALL)
    if not m:
        return ({}, text)
    raw = m.group(1)
    body = m.group(2)
    fm = {}
    lines = raw.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        if ":" in line and not line.startswith((" ", "-")):
            k, _, v = line.partition(":")
            k = k.strip()
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
                v = v[1:-1]
            j = i + 1
            while j < len(lines) and (lines[j].startswith(" ") or lines[j].startswith("\t")):
                cont = lines[j].strip()
                # Only break on "key: value" pattern (start of new key)
                if re.match(r"^[a-zA-Z_][\w-]*:\s", cont):
                    break
                v = (v + " " + cont).strip() if v else cont
                j += 1
            fm[k] = v
            i = j
            continue
        i += 1
    return fm, body


def missing_path_errors(body: str) -> list[str]:
    errs = []
    for ref in sorted(set(PATH_REF.findall(body))):
        if (REPO_ROOT / ref).exists():
            continue
        errs.append(f"  - referenced path does not exist: {ref}")
    return errs


def check_one_skill(skill_md, allow_tool_vocab):
    errs = []

    fm, body = parse_frontmatter(skill_md)
    name = fm.get("name", "").strip()

    for key in REQUIRED_METADATA:
        if not fm.get(key, "").strip():
            errs.append(f"  - missing required metadata: {key}")

    if name:
        if not re.match(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$", name):
            errs.append(
                f"  - name must be lowercase kebab-case with single hyphens: got {name!r}"
            )
        if name != skill_md.parent.name:
            errs.append(
                f"  - name {name!r} does not match folder {skill_md.parent.name!r}"
            )

    status = fm.get("status", "").strip()
    if status and status not in STATUS_VALUES:
        errs.append(
            f"  - status must be active|draft|deprecated (got {status!r})"
        )
    source = fm.get("source", "").strip()
    if source and source not in SOURCE_VALUES:
        errs.append(f"  - source must be local|bundled|external (got {source!r})")

    desc = fm.get("description", "")
    if not desc:
        errs.append("  - missing description")
    else:
        triggers = list(TRIGGER_PATTERN.finditer(desc))
        if not triggers:
            errs.append(
                f'  - description must contain a trigger phrase '
                f'("Use when...", "Use on...", "Apply on...", etc.): '
                f'{desc[:80]!r}'
            )
        elif len(triggers) > 1:
            errs.append(
                f"  - description must contain exactly one trigger phrase "
                f"(found {len(triggers)})"
            )
        if len(desc) < 50 or len(desc) > 500:
            errs.append(f"  - description length {len(desc)} out of range [50, 500]")

    body_bytes = body.encode("utf-8")
    line_count = len(body.splitlines())
    if len(body_bytes) > 8 * 1024:
        errs.append(
            f"  - body is {len(body_bytes)} bytes (house target max 8192 = 8 KB)"
        )
    if line_count > 150:
        errs.append(f"  - body is {line_count} lines (house target max 150)")

    if not allow_tool_vocab:
        for term in TOOL_VOCAB:
            if re.search(rf"\b{term}\b", body):
                errs.append(f'  - body mentions tool name "{term}" (use action verbs instead)')

    refs_dir = skill_md.parent / "references"
    if not refs_dir.exists() and line_count > 80:
        errs.append(
            f"  - body is {line_count} lines without references/ subdir "
            f"(split if heavy; max 80 lines without references/)"
        )

    if re.search(r"^#+\s*anti-?patterns?\s*$", body, re.IGNORECASE | re.MULTILINE):
        ap_section = re.split(
            r"^#+\s*anti-?patterns?\s*$",
            body,
            maxsplit=2,
            flags=re.IGNORECASE | re.MULTILINE,
        )
        if len(ap_section) >= 2:
            ap_content = ap_section[1].split("##", 1)[0]
            bullets = re.findall(r"^\s*[-*]\s+.+", ap_content, re.MULTILINE)
            if len(bullets) < 2:
                errs.append("  - anti-patterns section has < 2 bullets")
    else:
        errs.append("  - missing Anti-patterns section (e.g., ## Anti-patterns)")

    if "verification checklist" in body.lower():
        vc = body.lower().split("verification checklist", 1)[1]
        vc = vc.split("\n## ", 1)[0]
        checks = re.findall(r"\[[ xX]\]", vc)
        if len(checks) < 2:
            errs.append("  - Verification checklist has < 2 items")
    else:
        WARNINGS.append(f"WARN {skill_md}: missing Verification Checklist section")

    ratio = duplicate_line_ratio(body)
    if ratio > DUPLICATE_LINE_LIMIT:
        errs.append(
            f"  - duplicate line ratio {ratio:.2f} exceeds {DUPLICATE_LINE_LIMIT:.2f}"
        )

    errs.extend(secret_errors(body))
    errs.extend(missing_path_errors(body))
    stale_year_warnings(skill_md, body)

    return errs


def check_one_agent(agent_md):
    errs = []
    fm, body = parse_frontmatter(agent_md)
    name = fm.get("name", agent_md.parent.name)

    if not name.startswith("af-"):
        errs.append(f"  - agent name must start with 'af-' (got {name!r})")

    if name.replace("af-", "") in BUILTIN_AGENT_NAMES:
        errs.append(f"  - agent name {name!r} collides with a built-in (after stripping 'af-' prefix)")

    if len(body.strip()) < 100:
        errs.append("  - agent body is < 100 chars (probably empty)")

    model = fm.get("model", "").lower()
    if model and model not in {"opus", "sonnet", "haiku", "inherit", ""}:
        errs.append(f"  - model must be opus|sonnet|haiku|inherit (got {model!r})")

    return errs


def main():
    parser = argparse.ArgumentParser(description="Static quality evaluation for skills and agents")
    parser.add_argument("--allow-tool-vocab", action="store_true",
                        help="skip the tool-name vocabulary check (transition use)")
    parser.add_argument("--target", default=None,
                        help="specific SKILL.md, AGENT.md, or containing folder")
    args = parser.parse_args()

    target = None
    if args.target:
        target = Path(args.target).resolve()
        if target.is_dir():
            candidate = target / "SKILL.md"
            target = candidate if candidate.exists() else target
        if not target.exists():
            print(f"foundry-eval: target does not exist: {args.target}", file=sys.stderr)
            sys.exit(2)

    all_errs = {}

    for skill_md in sorted(SKILLS_DIR.rglob("SKILL.md")):
        if target is not None and skill_md.resolve() != target:
            continue
        errs = check_one_skill(skill_md, args.allow_tool_vocab)
        all_errs[str(skill_md.relative_to(REPO_ROOT))] = errs

    if AGENTS_DIR.exists():
        for agent_md in sorted(AGENTS_DIR.rglob("AGENT.md")):
            if target is not None and agent_md.resolve() != target:
                continue
            errs = check_one_agent(agent_md)
            all_errs[str(agent_md.relative_to(REPO_ROOT))] = errs

    if target is not None and not all_errs:
        print(
            f"foundry-eval: --target matched no SKILL.md or AGENT.md: {args.target}",
            file=sys.stderr,
        )
        sys.exit(2)

    seen_names = {}
    for path_str in list(all_errs.keys()):
        try:
            fm, _ = parse_frontmatter(REPO_ROOT / path_str)
            n = fm.get("name")
            if n:
                if n in seen_names and seen_names[n] != path_str:
                    all_errs.setdefault(path_str, []).append(
                        f"  - duplicate name {n!r} (also in {seen_names[n]})"
                    )
                else:
                    seen_names[n] = path_str
        except Exception:
            pass

    passed = sum(1 for e in all_errs.values() if not e)
    failed = sum(1 for e in all_errs.values() if e)
    print(f"foundry-eval (static): {passed} passed, {failed} failed")
    for path, errs in all_errs.items():
        if errs:
            print(f"\n{path}:")
            for e in errs:
                print(e)
    for warning in WARNINGS:
        print(warning)

    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
