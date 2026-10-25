#!/usr/bin/env python3
"""Fail when catalog counts, hook indexes, or surfaced versions drift from disk.

Counts are derived from skills/core/*/SKILL.md, skills/optional/*/SKILL.md and
agents/*/AGENT.md; package.json is the only version source. Nothing in this
gate needs a manual constant when a skill or agent is added or removed.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ERRORS: list[str] = []


def check(condition: bool, message: str) -> None:
    if not condition:
        ERRORS.append(message)


def check_patterns(text: str, label: str, patterns: list[tuple[str, tuple[str, ...]]]) -> None:
    for pattern, expected in patterns:
        match = re.search(pattern, text)
        check(match is not None, f"{label} is missing {pattern}")
        if match:
            actual = match.groups()
            check(
                actual == expected,
                f"{label} reports {'/'.join(actual)}; expected {'/'.join(expected)}",
            )


def main() -> int:
    skills_root = ROOT / "skills"
    core = sorted(p for p in (skills_root / "core").glob("*") if (p / "SKILL.md").is_file())
    optional = sorted(p for p in (skills_root / "optional").glob("*") if (p / "SKILL.md").is_file())
    total = len(core) + len(optional)
    skill_names = {p.name for p in core + optional}
    agents = sorted(p.parent for p in (ROOT / "agents").glob("*/AGENT.md"))
    agent_count = len(agents)

    package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    version = package["version"]

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    web = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    catalog = (ROOT / "web" / "catalog.html").read_text(encoding="utf-8")
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    server = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))

    check_patterns(
        readme,
        "README",
        [
            (r"Core skills \((\d+)\)", (str(len(core)),)),
            (r"Optional skills \((\d+)\)", (str(len(optional)),)),
            (r"(\d+) original skills", (str(total),)),
            (
                r"(\d+) disciplines \((\d+) core \+ (\d+) optional\)",
                (str(total), str(len(core)), str(len(optional))),
            ),
            (r"\*\*(\d+) skills, (\d+) agents\.\*\*", (str(total), str(agent_count))),
            (r"### Agents \((\d+)\)", (str(agent_count),)),
            (
                r"\*\*(\d+) core \+ (\d+) optional = (\d+) skills\*\*",
                (str(len(core)), str(len(optional)), str(total)),
            ),
            (r"badge/version-(\d+\.\d+\.\d+)-", (version,)),
        ],
    )
    check_patterns(
        web,
        "web/index.html",
        [
            (r"(\d+) original skills", (str(total),)),
            (r"(\d+) core \+ (\d+) optional", (str(len(core)), str(len(optional)))),
            (r"(\d+) agents", (str(agent_count),)),
        ],
    )
    check_patterns(
        package.get("description", ""),
        "package.json description",
        [
            (r"(\d+) original skills", (str(total),)),
        ],
    )

    check(
        f'id="cat-total">{total}<' in catalog,
        f"web/catalog.html static total is not {total}",
    )
    check(
        f'id="cat-agents">{agent_count}<' in catalog,
        f"web/catalog.html static agent count is not {agent_count}",
    )
    check(
        catalog.count('class="skill-card"') >= total,
        "web/catalog.html does not contain the static skill fallback cards",
    )

    for bucket in plugin.get("skills", []):
        check((ROOT / bucket.lstrip("./")).is_dir(), f"plugin bucket missing: {bucket}")

    # Every catalog entry on disk must be linked from the README catalog.
    for skill_dir in core + optional:
        rel = f"skills/{skill_dir.parent.name}/{skill_dir.name}/SKILL.md"
        check(f"({rel})" in readme, f"README catalog is missing ({rel})")
    for agent_dir in agents:
        rel = f"agents/{agent_dir.name}/AGENT.md"
        check(f"({rel})" in readme, f"README catalog is missing ({rel})")

    # Hook indexes must list exactly the skills on disk.
    for index_name in ("skill-index.txt", "skill-index-full.txt"):
        index_path = ROOT / "hooks" / index_name
        check(index_path.is_file(), f"hooks/{index_name} is missing")
        if index_path.is_file():
            names = [
                line[2:].split(":", 1)[0]
                for line in index_path.read_text(encoding="utf-8").splitlines()
                if line.startswith("- ")
            ]
            check(
                set(names) == skill_names and len(names) == total,
                f"hooks/{index_name} lists {len(names)} skills; disk has {total} "
                "(regenerate with scripts/gen-skill-index.py)",
            )

    for stale in ("25 core + 10 optional", "35 original skills"):
        check(stale not in readme and stale not in web, f"stale count remains: {stale}")

    check(
        plugin.get("version") == version,
        f"plugin.json version {plugin.get('version')} != package.json {version}",
    )
    pyproject_version = re.search(r'(?m)^version\s*=\s*"([^"]+)"', pyproject)
    check(
        bool(pyproject_version) and pyproject_version.group(1) == version,
        f"pyproject.toml version {pyproject_version.group(1) if pyproject_version else '?'} != package.json {version}",
    )
    check(
        server.get("version") == version,
        f"server.json version {server.get('version')} != package.json {version}",
    )
    for i, package_entry in enumerate(server.get("packages", [])):
        check(
            package_entry.get("version") == version,
            f"server.json packages[{i}].version {package_entry.get('version')} != {version}",
        )

    if ERRORS:
        print("catalog check failed:")
        for error in ERRORS:
            print(f"  - {error}")
        return 1
    print(
        f"catalog ok: {len(core)} core + {len(optional)} optional = {total} skills, "
        f"{agent_count} agents, version {version}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
