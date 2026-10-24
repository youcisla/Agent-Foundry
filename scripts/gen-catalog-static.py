#!/usr/bin/env python3
"""Regenerate the static catalog fallback in web/catalog.html.

Reads the generated web/site-data.js so the fallback matches the same skill and
agent records the client-side catalog uses. The fallback is what crawlers and
non-JavaScript clients see.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE_DATA = ROOT / "web" / "site-data.js"
CATALOG = ROOT / "web" / "catalog.html"
MARKER = "<!-- static-catalog:start -->"


def payload(text: str, name: str) -> list[dict]:
    match = re.search(r"const " + name + r" = (\[.*?\]);", text, re.S)
    if not match:
        raise SystemExit(f"missing {name} in {SITE_DATA}")
    return json.loads(match.group(1))


def cards(items: list[dict], tag: str, is_agent: bool = False) -> str:
    out: list[str] = []
    for item in sorted(items, key=lambda entry: entry["id"]):
        item_id = html.escape(str(item["id"]))
        name = html.escape(str(item.get("name") or item_id))
        description = html.escape(str(item.get("description") or "").strip())
        version = html.escape(str(item.get("version") or ""))
        meta = html.escape(str(item.get("model") or "")) if is_agent else f"{item.get('lines', '')} lines"
        label = "agent" if is_agent else str(item.get("category") or tag.removeprefix("tag-"))
        out.append(
            f'<a class="skill-card" href="/catalog#{item_id}" '
            'style="text-decoration:none;color:inherit;display:block">'
            f'<h3><span class="name">{name}</span><span class="id">{item_id}</span></h3>'
            f'<div class="desc" title="{description}">{description}</div>'
            f'<div class="meta"><span class="tag {tag}">{html.escape(label)}</span>'
            f"<span>{meta}</span><span>{version}</span></div></a>"
        )
    return "\n".join(out)


def replace_grid(text: str, grid: str, content: str) -> str:
    pattern = re.compile(
        r'(<div class="skill-grid" id="' + grid + r'">.*?'
        r"<!-- static-catalog:start -->).*?(<!-- static-catalog:end -->)",
        re.S,
    )
    new, count = pattern.subn(
        lambda match: match.group(1) + "\n" + content + "\n" + match.group(2),
        text,
        count=1,
    )
    if count != 1:
        raise SystemExit(f"static catalog markers missing for {grid}")
    return new


def main() -> int:
    data = SITE_DATA.read_text(encoding="utf-8")
    skills = payload(data, "SKILLS")
    agents = payload(data, "AGENTS")
    core = [entry for entry in skills if entry.get("category") == "core"]
    optional = [entry for entry in skills if entry.get("category") == "optional"]

    text = CATALOG.read_text(encoding="utf-8")
    text = replace_grid(text, "agents-grid", cards(agents, "tag-agent", is_agent=True))
    text = replace_grid(text, "core-grid", cards(core, "tag-core"))
    text = replace_grid(text, "opt-grid", cards(optional, "tag-opt"))
    text = re.sub(r'(id="cat-total">)\d+(<)', rf"\g<1>{len(skills)}\g<2>", text, count=1)
    text = re.sub(r'(id="cat-agents">)\d+(<)', rf"\g<1>{len(agents)}\g<2>", text, count=1)
    text = re.sub(r'(id="cat-core-count">)\d+(<)', rf"\g<1>{len(core)}\g<2>", text, count=1)
    text = re.sub(r'(id="cat-opt-count">)\d+(<)', rf"\g<1>{len(optional)}\g<2>", text, count=1)
    CATALOG.write_text(text, encoding="utf-8", newline="\n")
    print(f"catalog fallback: {len(core)} core, {len(optional)} optional, {len(agents)} agents")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
