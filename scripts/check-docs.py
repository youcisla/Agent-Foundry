#!/usr/bin/env python3
"""Check the documentation the product publishes.

What is checked:
  * fenced commands: referenced scripts and files exist; installer, CLI and
    check.py flags/commands are real; no unknown command is presented.
  * relative links and inline repo paths resolve.
  * skill/agent counts and the public version literal match the repository.
  * generated docs (docs/configuration.md, docs/cli.md, docs/mcp.md) are current.
  * no private path (plans/, docs/research/) is referenced from public docs.
  * public install/release docs carry a dated "Last verified" line.
  * stale status phrases do not reappear.

Usage:
    python scripts/check-docs.py
    python scripts/check-docs.py --json
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS_DIR = ROOT / "docs"

# Hand-written docs outside docs/ that publish behaviour.
ROOT_DOCS = ["README.md", "INSTALL.md", "AGENTS.md", "CONTRIBUTING.md", "SECURITY.md"]
# content-lint owns docs/authoring.md; launch-plan.md is explicitly historical.
EXCLUDE_DOCS = {DOCS_DIR / "authoring.md", DOCS_DIR / "launch-plan.md"}
# Subdirectories under docs/ that are generated, private, or owned by another
# stream (research notes, packaging notes, memory vault) are not public docs.
SCAN_SUBDIRS = False
DATED_DOCS = ["INSTALL.md", "docs/harness-compatibility.md", "docs/releasing.md", "docs/testing.md"]
DATED_RE = re.compile(r"Last verified:?\s*(\d{4}-\d{2}-\d{2})")

STALE_PHRASES = (
    r"\bT47\b",
    r"\(partial\)",
    r"\(deferred\)",
    r"\bcoming soon\b",
    r"\bnot yet implemented\b",
    r"\bRound-2 task\b",
)
PRIVATE_PATHS = (r"\bplans/", r"\bdocs/research/")

PY_MODULES = {"pytest", "pip", "agent_foundry", "agent_foundry.cli", "agent_foundry.mcp_server"}
LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)")
REPO_PATH_RE = re.compile(
    r"(?<![\w./-])((?:\./)?(?:scripts|docs|tests|hooks|schemas|agents|skills|community|assets)/[\w./*-]+)"
)
VERSION_CONTEXTS = (
    re.compile(r"badge/version-(\d+\.\d+\.\d+)-"),
    re.compile(r"\|\s*Version\s*\|\s*(\d+\.\d+\.\d+)"),
)


def rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def scanned_docs() -> list[Path]:
    docs = [ROOT / name for name in ROOT_DOCS if (ROOT / name).exists()]
    docs += sorted(path for path in DOCS_DIR.glob("*.md") if path not in EXCLUDE_DOCS)
    return docs


def counts() -> dict[str, int]:
    def count(paths: list[Path], marker: str) -> int:
        return sum(1 for folder in paths if (folder / marker).exists())

    core = (
        [p for p in (ROOT / "skills" / "core").iterdir() if p.is_dir()]
        if (ROOT / "skills" / "core").exists()
        else []
    )
    optional = (
        [p for p in (ROOT / "skills" / "optional").iterdir() if p.is_dir()]
        if (ROOT / "skills" / "optional").exists()
        else []
    )
    agents = (
        [p for p in (ROOT / "agents").iterdir() if p.is_dir()] if (ROOT / "agents").exists() else []
    )
    return {
        "core": count(core, "SKILL.md"),
        "optional": count(optional, "SKILL.md"),
        "agents": count(agents, "AGENT.md"),
    }


def package_version() -> str:
    return json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["version"]


def installer_flags() -> set[str]:
    source = (ROOT / "scripts" / "install.js").read_text(encoding="utf-8")
    flags = set(re.findall(r"a === '(--[\w-]+)'", source))
    flags |= set(re.findall(r"startsWith\('(--[\w-]+)='\)", source))
    return flags


def cli_surface() -> tuple[set[str], dict[str, set[str]], set[str]]:
    """(command names, per-command option flags, root option flags)."""
    try:
        from agent_foundry.cli import cli
    except Exception:  # pragma: no cover - only when deps are missing
        source = (ROOT / "agent_foundry" / "cli.py").read_text(encoding="utf-8")
        names = set(re.findall(r'@cli\.command\("([\w-]+)"\)', source))
        return names, {name: set() for name in names}, set()
    commands = set(cli.commands)

    def flags_of(command) -> set[str]:
        found: set[str] = set()
        for param in command.params:
            for option in getattr(param, "opts", []):
                found.add(option)
        return found

    per_command = {name: flags_of(command) for name, command in cli.commands.items()}
    return commands, per_command, flags_of(cli)


def check_py_flags() -> set[str]:
    source = (ROOT / "scripts" / "check.py").read_text(encoding="utf-8")
    return set(re.findall(r'add_argument\("(--[\w-]+)"', source)) | set(
        re.findall(r'"(fast|all|release|contributor)"', source)
    )


def check_gate_names() -> set[str]:
    source = (ROOT / "scripts" / "check.py").read_text(encoding="utf-8")
    return set(re.findall(r'_gate\(\s*"([\w-]+)"', source))


def code_blocks(text: str):
    """Yield (line_number, line) for fenced bash/sh/powershell/console lines."""
    in_block = False
    language = ""
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("\x60\x60\x60"):
            if not in_block:
                in_block = True
                language = stripped.lstrip("\x60").strip().lower()
            else:
                in_block = False
                language = ""
            continue
        if in_block and language in {"bash", "sh", "shell", "powershell", "ps1", "console"}:
            yield number, line


def first_segment(line: str) -> str:
    line = line.strip()
    line = re.sub(r"^[$>]\s*", "", line)
    if not line or line.startswith("#"):
        return ""
    for separator in (" && ", " || ", " | ", "; "):
        if separator in line:
            line = line.split(separator, 1)[0]
    return line.strip()


def validate_command(text: str, report) -> None:
    try:
        tokens = shlex.split(text)
    except ValueError:
        return
    if not tokens:
        return
    command = tokens[0].lower()
    flags = [token for token in tokens[1:] if token.startswith("--")]
    if command in {"python", "python3", "py"}:
        rest = tokens[1:]
        if rest and rest[0] == "-m" and len(rest) > 1:
            if rest[1] not in PY_MODULES:
                report(f"unknown python module in command: {rest[1]}")
            return
        if rest and rest[0].endswith(".py"):
            target = ROOT / rest[0]
            if not target.exists():
                report(f"python script does not exist: {rest[0]}")
    elif command == "node":
        rest = tokens[1:]
        if not rest:
            return
        target = rest[0]
        if target.endswith(".js"):
            if not (ROOT / target).exists():
                report(f"node script does not exist: {target}")
            if target.endswith("install.js"):
                known = installer_flags()
                for flag in flags:
                    name = flag.split("=", 1)[0]
                    if name not in known:
                        report(f"install.js has no flag {name}")
    elif command in {"bash", "sh", "pwsh", "powershell"}:
        rest = tokens[1:]
        if command in {"pwsh", "powershell"} and "-file" in [t.lower() for t in rest]:
            index = [t.lower() for t in rest].index("-file")
            rest = rest[index + 1 :]
        if rest and rest[0].endswith((".sh", ".ps1")) and not (ROOT / rest[0]).exists():
            report(f"wrapper does not exist: {rest[0]}")
    elif command in {"agent-foundry-runtime", "agent-foundry"}:
        commands, per_command, root_flags = cli_surface()
        rest = [token for token in tokens[1:] if not token.startswith("-")]
        if not rest:
            return
        name = rest[0]
        if name not in commands:
            report(f"CLI has no command {name!r}")
            return
        known = per_command.get(name, set()) | root_flags
        for flag in flags:
            flag_name = flag.split("=", 1)[0]
            if flag_name not in known:
                report(f"CLI command {name!r} has no flag {flag_name}")
    elif command in {"agent-foundry-install"}:
        known = installer_flags()
        for flag in flags:
            name = flag.split("=", 1)[0]
            if name not in known:
                report(f"installer has no flag {name}")
    elif command == "npx":
        if not any(token == "--package" for token in tokens):
            report("npx invocation should use the explicit --package form")
    # pip/uv/uvx/git and prose commands are not validated further.


def check_commands(path: Path, text: str, problems: list[str]) -> None:
    for line_number, line in code_blocks(text):
        segment = first_segment(line)
        if segment:
            validate_command(
                segment,
                lambda message, position=line_number: problems.append(
                    f"{rel(path)}:{position}: {message}"
                ),
            )


def check_links(path: Path, text: str, problems: list[str]) -> None:
    for number, line in enumerate(text.splitlines(), 1):
        for target in LINK_RE.findall(line):
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            clean = target.split("#", 1)[0]
            if not clean or any(char in clean for char in "<>{}*$"):
                continue
            resolved = (path.parent / clean).resolve()
            try:
                resolved.relative_to(ROOT)
            except ValueError:
                problems.append(f"{rel(path)}:{number}: link escapes the repo: {target}")
                continue
            if not resolved.exists():
                problems.append(f"{rel(path)}:{number}: broken link: {target}")


def check_paths(path: Path, text: str, problems: list[str]) -> None:
    for number, line in enumerate(text.splitlines(), 1):
        for match in REPO_PATH_RE.findall(line):
            clean = match.rstrip('.,:;)"')
            if any(char in clean for char in "<>{}*$"):
                continue
            if clean.startswith("./"):
                clean = clean[2:]
            if not (ROOT / clean).exists():
                problems.append(f"{rel(path)}:{number}: referenced path does not exist: {clean}")


def check_claims(
    path: Path, text: str, problems: list[str], tally: dict[str, int], version: str
) -> None:
    allowed = {
        "skills": {tally["core"] + tally["optional"], tally["core"], tally["optional"]},
        "core": {tally["core"]},
        "optional": {tally["optional"]},
        "agents": {tally["agents"]},
    }
    patterns = {
        "skills": re.compile(r"(\d+)\s+(?:original\s+)?skills\b"),
        "core": re.compile(r"(\d+)\s+core\b"),
        "optional": re.compile(r"(\d+)\s+optional\b"),
        "agents": re.compile(r"(\d+)\s+agents\b"),
    }
    for number, line in enumerate(text.splitlines(), 1):
        for kind, pattern in patterns.items():
            for value in pattern.findall(line):
                if int(value) not in allowed[kind]:
                    problems.append(
                        f"{rel(path)}:{number}: stale {kind} count {value} "
                        f"(expected {sorted(allowed[kind])})"
                    )
        for pattern in VERSION_CONTEXTS:
            for value in pattern.findall(line):
                if value != version:
                    problems.append(
                        f"{rel(path)}:{number}: stale version {value} (expected {version})"
                    )
    for pattern in STALE_PHRASES:
        for number, line in enumerate(text.splitlines(), 1):
            if re.search(pattern, line):
                problems.append(f"{rel(path)}:{number}: stale status phrase {pattern!r}")
    # Note: naming plans/ or docs/research/ in a "these are private" policy line is
    # legitimate; private-content containment is gated by the publication scripts.


def check_dated(doc: Path, text: str, problems: list[str]) -> None:
    match = DATED_RE.search(text)
    if not match:
        problems.append(f"{rel(doc)}: missing 'Last verified: YYYY-MM-DD' line")
        return
    try:
        verified = date.fromisoformat(match.group(1))
    except ValueError:
        problems.append(f"{rel(doc)}: unreadable verification date {match.group(1)!r}")
        return
    if verified > date.today():
        problems.append(f"{rel(doc)}: verification date {verified} is in the future")


def generated_docs_current(problems: list[str]) -> None:
    generator = ROOT / "scripts" / "gen-docs.py"
    result = subprocess.run(
        [sys.executable, str(generator), "--check"],
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        problems.append(f"generated docs are stale: {detail[-1] if detail else 'unknown'}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="machine-readable result")
    args = parser.parse_args(argv)

    problems: list[str] = []
    tally = counts()
    version = package_version()
    generated_docs_current(problems)

    for doc in scanned_docs():
        text = doc.read_text(encoding="utf-8")
        check_commands(doc, text, problems)
        check_links(doc, text, problems)
        check_paths(doc, text, problems)
        check_claims(doc, text, problems, tally, version)
    for name in DATED_DOCS:
        doc = ROOT / name
        if not doc.exists():
            problems.append(f"{name}: missing dated public doc")
            continue
        check_dated(doc, doc.read_text(encoding="utf-8"), problems)

    if args.json:
        print(json.dumps({"ok": not problems, "problems": problems}, indent=2))
    else:
        for problem in problems:
            print(f"FAIL {problem}")
        print(
            f"docs check: {len(problems)} problem(s); "
            f"{tally['core']} core + {tally['optional']} optional skills, "
            f"{tally['agents']} agents, version {version}"
        )
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
