#!/usr/bin/env python3
"""Fail when catalog counts or the MCP version drift from the filesystem."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ERRORS: list[str] = []


def check(condition: bool, message: str) -> None:
    if not condition:
        ERRORS.append(message)


def main() -> int:
    skills_root = ROOT / "skills"
    core = sorted(p for p in (skills_root / "core").glob("*") if (p / "SKILL.md").is_file())
    optional = sorted(p for p in (skills_root / "optional").glob("*") if (p / "SKILL.md").is_file())
    total = len(core) + len(optional)

    package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    version = package["version"]

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    web = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    catalog = (ROOT / "web" / "catalog.html").read_text(encoding="utf-8")
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    server = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))

    check(len(core) == 31, f"skills/core has {len(core)} skills; expected 31")
    check(len(optional) == 10, f"skills/optional has {len(optional)} skills; expected 10")
    check(total == 41, f"catalog has {total} skills; expected 41")
    check(
        catalog.count('class="skill-card"') >= total,
        "web/catalog.html does not contain the static skill fallback cards",
    )
    check('id="cat-total">41<' in catalog, "web/catalog.html static total is not 41")
    check('id="cat-agents">3<' in catalog, "web/catalog.html static agent count is not 3")

    for bucket in plugin.get("skills", []):
        check((ROOT / bucket.lstrip("./")).is_dir(), f"plugin bucket missing: {bucket}")

    for pattern, expected in (
        (r"Core skills \((\d+)\)", 31),
        (r"Optional skills \((\d+)\)", 10),
    ):
        match = re.search(pattern, readme)
        check(bool(match), f"README is missing {pattern}")
        if match:
            check(int(match.group(1)) == expected, f"README {pattern} is {match.group(1)}; expected {expected}")

    for pattern, expected in (
        (r"(\d+) original skills", 41),
        (r"(\d+) core \+ (\d+) optional", (31, 10)),
    ):
        match = re.search(pattern, web)
        check(bool(match), f"web/index.html is missing {pattern}")
        if match and expected == 41:
            check(int(match.group(1)) == 41, f"web/index.html reports {match.group(1)} skills; expected 41")
        if match and isinstance(expected, tuple):
            check(
                (int(match.group(1)), int(match.group(2))) == expected,
                f"web/index.html reports {match.group(1)} core + {match.group(2)} optional; expected 31 + 10",
            )

    for stale in ("25 core + 10 optional", "35 original skills"):
        check(stale not in readme and stale not in web, f"stale count remains: {stale}")

    check(server.get("version") == version, f"server.json version {server.get('version')} != package.json {version}")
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
    print(f"catalog ok: {len(core)} core + {len(optional)} optional = {total} skills, version {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
