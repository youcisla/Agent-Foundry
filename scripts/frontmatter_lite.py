"""Small, dependency-free YAML frontmatter reader.

Handles the subset used by SKILL.md and AGENT.md files: scalar keys, plain
multiline values, single- or double-quoted multiline values, and block lists.
It intentionally does not try to be a general YAML parser.
"""

from __future__ import annotations

import re

FRONTMATTER_RE = re.compile(r"^---\r?\n(.*?)\r?\n---\r?\n?(.*)", re.DOTALL)


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1]
    return value


def parse_frontmatter(text: str) -> tuple[dict[str, object], str] | tuple[None, str]:
    match = FRONTMATTER_RE.match(text)
    if not match:
        return None, text

    result: dict[str, object] = {}
    current_key: str | None = None
    parts: list[str] = []
    list_mode = False

    def flush() -> None:
        nonlocal current_key, parts, list_mode
        if current_key is None:
            return
        if list_mode:
            result[current_key] = [_unquote(part) for part in parts if part.strip()]
        else:
            result[current_key] = _unquote(" ".join(part.strip() for part in parts if part.strip()))
        current_key = None
        parts = []
        list_mode = False

    for line in match.group(1).splitlines():
        if not line.strip():
            continue
        if not line.startswith((" ", "\t", "-")) and ":" in line:
            flush()
            key, _, value = line.partition(":")
            current_key = key.strip()
            if value.strip():
                parts = [value.strip()]
            continue
        if current_key is None:
            continue
        stripped = line.lstrip()
        if stripped.startswith("- "):
            list_mode = True
            parts.append(stripped[2:].strip())
            continue
        parts.append(stripped)

    flush()
    return result, match.group(2)
