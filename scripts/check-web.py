#!/usr/bin/env python3
"""Web regression gate (Round 2, N27).

Checks the generated static site in web/ against the Round-2 promises:
payload budgets, no external resources, no polling, unique ids, canonical
pages and links, metadata and sitemap coverage, visible metrics parity with
web/metrics.js, no personal paths, and manifest coverage.

Usage:
  python scripts/check-web.py            # check the current build
  python scripts/check-web.py --self-test  # prove each rule fails on a defect
  python scripts/check-web.py --json

Exit codes: 0 pass, 1 one or more named checks failed, 2 usage error.
No browser, no network, standard library only. Runtime target: under 10 s.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import shutil
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
BASE_URL = "https://youcisla-agents.vercel.app"
BUDGETS = {"home": 60 * 1024, "list": 60 * 1024, "detail": 30 * 1024, "other": 60 * 1024}
PAGE_ROUTES = {
    "index.html": "/",
    "catalog.html": "/catalog",
    "why.html": "/why",
    "architecture.html": "/architecture",
    "docs.html": "/docs",
}
RESOURCE_ATTRS = {
    ("script", "src"),
    ("link", "href"),
    ("img", "src"),
    ("iframe", "src"),
    ("source", "src"),
    ("video", "src"),
    ("audio", "src"),
}
LINK_RESOURCE_RELS = {"stylesheet", "icon", "preload", "modulepreload", "manifest"}
PERSONAL_PATTERNS = (
    re.compile(r"[A-Za-z]:\\Users\\[A-Za-z0-9._-]+"),
    re.compile(r"/Users/[A-Za-z0-9._-]+/"),
    re.compile(r"/home/[A-Za-z0-9._-]+/"),
    re.compile(r"\.delivery\.json"),
    re.compile(r"plans/MASTER_IMPROVEMENT|plans/research|docs/research/"),
    re.compile(r"\.archify[/\\]"),
)
POLLING_PATTERNS = ("setInterval", "EventSource", "visibilitychange", "XMLHttpRequest", "WebSocket")
FORBIDDEN_CLAIMS = (
    "Updated on every commit",
    "15% boost",
    "15% higher",
    "all gates pass",
    "22 commands",
    "19 CLI",
)


class PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ids: list[str] = []
        self.resources: list[str] = []
        self.meta: dict[str, str] = {}
        self.canonical = ""
        self.title = ""
        self.h1_count = 0
        self.lang = ""
        self.og_title = ""
        self.scripts_inline: list[str] = []
        self._in_title = False
        self._in_script = False
        self._script_body: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        data = {key: (value or "") for key, value in attrs}
        if "id" in data:
            self.ids.append(data["id"])
        if tag == "html":
            self.lang = data.get("lang", "")
        if tag == "title":
            self._in_title = True
        if tag == "h1":
            self.h1_count += 1
        if tag == "meta":
            name = data.get("name") or data.get("property")
            if name:
                self.meta[name] = data.get("content", "")
                if name == "og:title":
                    self.og_title = data.get("content", "")
        if tag == "link":
            if data.get("rel") == "canonical":
                self.canonical = data.get("href", "")
            if data.get("rel") in LINK_RESOURCE_RELS and data.get("href"):
                self.resources.append(data["href"])
        if tag == "script":
            if data.get("src"):
                self.resources.append(data["src"])
            else:
                self._in_script = True
                self._script_body = []
        if (tag, "src") in RESOURCE_ATTRS and data.get("src"):
            self.resources.append(data["src"])

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if tag == "script" and self._in_script:
            self._in_script = False
            self.scripts_inline.append("".join(self._script_body))

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        if self._in_script:
            self._script_body.append(data)


def parse_page(path: Path) -> PageParser:
    parser = PageParser()
    parser.feed(path.read_text(encoding="utf-8"))
    return parser


def page_route(rel: str) -> str:
    if rel in PAGE_ROUTES:
        return PAGE_ROUTES[rel]
    if rel.startswith("skills/") and rel.endswith(".html"):
        return "/skills/" + rel[len("skills/") : -len(".html")]
    if rel.startswith("agents/") and rel.endswith(".html"):
        return "/agents/" + rel[len("agents/") : -len(".html")]
    return "/" + rel[: -len(".html")] if rel.endswith(".html") else "/" + rel


def page_kind(rel: str) -> str:
    if rel == "index.html":
        return "home"
    if rel == "catalog.html":
        return "list"
    if rel.startswith(("skills/", "agents/")):
        return "detail"
    return "other"


def referenced_bytes(root: Path, rel: str, resources: list[str]) -> int:
    total = len(gzip.compress((root / rel).read_bytes(), 9))
    seen: set[str] = set()
    for resource in resources:
        if resource in seen or "://" in resource:
            continue
        seen.add(resource)
        target = root / resource.lstrip("/")
        if target.is_file() and target.suffix in (".css", ".js"):
            total += len(gzip.compress(target.read_bytes(), 9))
    return total


def load_manifest(root: Path) -> dict | None:
    path = root / "site-manifest.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def load_metrics(root: Path) -> dict | None:
    path = root / "metrics.js"
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    match = re.search(r"window\.AF_METRICS\s*=\s*(\{.*\})\s*;?\s*$", text, re.S)
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError:
        return None


def html_pages(root: Path) -> list[str]:
    return sorted(
        path.relative_to(root).as_posix() for path in root.rglob("*.html") if path.is_file()
    )


def check_manifest_coverage(root: Path) -> list[str]:
    problems: list[str] = []
    manifest = load_manifest(root)
    if manifest is None:
        return ["web/site-manifest.json is missing or invalid"]
    listed = {entry.get("path") for entry in manifest.get("files", [])}
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel == "site-manifest.json":
            continue
        if rel not in listed:
            problems.append(f"file not in build manifest: {rel}")
    for rel in sorted(item for item in listed if item):
        if not (root / str(rel)).is_file():
            problems.append(f"manifest lists a missing file: {rel}")
    return problems


def check_no_personal_paths(root: Path) -> list[str]:
    problems: list[str] = []
    for path in root.rglob("*"):
        if not path.is_file() or path.stat().st_size > 2_000_000:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        rel = path.relative_to(root).as_posix()
        for pattern in PERSONAL_PATTERNS:
            if pattern.search(text):
                problems.append(f"{rel} matches personal/private pattern {pattern.pattern}")
                break
    return problems


def check_external_resources(root: Path) -> list[str]:
    problems: list[str] = []
    for rel in html_pages(root):
        parser = parse_page(root / rel)
        for resource in parser.resources:
            parts = urlsplit(resource)
            if parts.scheme or parts.netloc:
                problems.append(f"{rel} requests external resource {resource}")
    for path in root.rglob("*.css"):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"url\(\s*['\"]?(?:https?:)?//", text):
            problems.append(f"{path.name} embeds external CSS asset near offset {match.start()}")
    return problems


def check_no_polling(root: Path) -> list[str]:
    problems: list[str] = []
    for path in sorted(root.rglob("*.js")):
        text = path.read_text(encoding="utf-8")
        for pattern in POLLING_PATTERNS:
            if pattern in text:
                problems.append(f"{path.name} contains polling/network primitive {pattern}")
    for rel in html_pages(root):
        for index, body in enumerate(parse_page(root / rel).scripts_inline):
            for pattern in (*POLLING_PATTERNS, "fetch("):
                if pattern in body:
                    problems.append(f"{rel} inline script #{index} contains {pattern}")
    return problems


def check_duplicate_ids(root: Path) -> list[str]:
    problems: list[str] = []
    for rel in html_pages(root):
        seen: set[str] = set()
        for element_id in parse_page(root / rel).ids:
            if element_id in seen:
                problems.append(f"{rel} repeats id {element_id!r}")
            seen.add(element_id)
    return problems


def check_budgets(root: Path) -> list[str]:
    problems: list[str] = []
    for rel in html_pages(root):
        parser = parse_page(root / rel)
        size = referenced_bytes(root, rel, parser.resources)
        kind = page_kind(rel)
        if size > BUDGETS[kind]:
            problems.append(f"{rel} weighs {size} gzip bytes; {kind} budget is {BUDGETS[kind]}")
    return problems


def check_catalog_links(root: Path) -> list[str]:
    problems: list[str] = []
    data_path = root / "data.json"
    if not data_path.is_file():
        return ["web/data.json is missing"]
    data = json.loads(data_path.read_text(encoding="utf-8"))
    catalog = (root / "catalog.html").read_text(encoding="utf-8")
    if 'id="af-record-ids"' not in catalog:
        problems.append("catalog.html has no legacy fragment resolver data")
    for skill in data.get("skills", []):
        href = 'href="/skills/' + str(skill["id"]) + '"'
        if href not in catalog:
            problems.append(f"catalog.html does not link {skill['id']}")
        if not (root / "skills" / (str(skill["id"]) + ".html")).is_file():
            problems.append(f"missing detail page for skill {skill['id']}")
    for agent in data.get("agents", []):
        href = 'href="/agents/' + str(agent["id"]) + '"'
        if href not in catalog:
            problems.append(f"catalog.html does not link {agent['id']}")
        if not (root / "agents" / (str(agent["id"]) + ".html")).is_file():
            problems.append(f"missing detail page for agent {agent['id']}")
    if (len(data.get("skills", [])) + len(data.get("agents", []))) != 44:
        problems.append("data.json does not contain 44 records")
    return problems


def check_metadata(root: Path) -> list[str]:
    problems: list[str] = []
    sitemap_path = root / "sitemap.xml"
    sitemap = sitemap_path.read_text(encoding="utf-8") if sitemap_path.is_file() else ""
    for rel in html_pages(root):
        parser = parse_page(root / rel)
        route = page_route(rel)
        expected_canonical = BASE_URL + route
        if not parser.title.strip():
            problems.append(f"{rel} has no title")
        if not parser.meta.get("description"):
            problems.append(f"{rel} has no meta description")
        if not parser.og_title:
            problems.append(f"{rel} has no og:title")
        if parser.canonical != expected_canonical:
            problems.append(
                f"{rel} canonical is {parser.canonical!r}, expected {expected_canonical!r}"
            )
        if parser.lang.lower() not in ("en", "en-us"):
            problems.append(f"{rel} has lang={parser.lang!r}")
        if parser.h1_count != 1:
            problems.append(f"{rel} has {parser.h1_count} h1 elements")
        if rel != "404.html" and "<loc>" + expected_canonical + "</loc>" not in sitemap:
            problems.append(f"{rel} is not listed in sitemap.xml")
    robots = (
        (root / "robots.txt").read_text(encoding="utf-8") if (root / "robots.txt").is_file() else ""
    )
    if "Sitemap:" not in robots:
        problems.append("robots.txt does not reference the sitemap")
    llms = (root / "llms.txt").read_text(encoding="utf-8") if (root / "llms.txt").is_file() else ""
    for route in ("/catalog", "/docs", "/architecture", "/why"):
        if BASE_URL + route not in llms:
            problems.append(f"llms.txt does not list {route}")
    return problems


def check_metrics_parity(root: Path) -> list[str]:
    problems: list[str] = []
    metrics = load_metrics(root)
    if metrics is None:
        return []
    for rel in html_pages(root):
        text = (root / rel).read_text(encoding="utf-8")
        for match in re.finditer(r'data-metric="([a-z_0-9]+)"[^>]*>([^<]*)<', text):
            key, shown = match.group(1), match.group(2).strip()
            if key == "gates":
                gates = metrics.get("gates")
                expected = str(len(gates)) if isinstance(gates, list) else None
            else:
                value = metrics.get(key)
                expected = None if value is None else str(value)
            if expected is None:
                problems.append(f"{rel} shows data-metric {key!r} but AF_METRICS has no value")
            elif shown != expected:
                problems.append(f"{rel} shows {key}={shown!r}; AF_METRICS says {expected!r}")
    return problems


def check_claims(root: Path) -> list[str]:
    problems: list[str] = []
    for path in root.rglob("*.html"):
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(root).as_posix()
        for claim in FORBIDDEN_CLAIMS:
            if claim in text:
                problems.append(f"{rel} still contains unsupported claim {claim!r}")
        for retired in ("site-data.js", "file-content.js", "graph-rf.json", "body_md"):
            if retired in text:
                problems.append(f"{rel} references retired asset {retired}")
    return problems


CHECKS = (
    ("manifest-coverage", check_manifest_coverage),
    ("no-personal-paths", check_no_personal_paths),
    ("no-external-resources", check_external_resources),
    ("no-polling", check_no_polling),
    ("unique-ids", check_duplicate_ids),
    ("payload-budgets", check_budgets),
    ("catalog-links", check_catalog_links),
    ("metadata-sitemap", check_metadata),
    ("metrics-parity", check_metrics_parity),
    ("claim-hygiene", check_claims),
)


def run_checks(root: Path) -> list[tuple[str, list[str]]]:
    return [(name, check(root)) for name, check in CHECKS]


def self_test() -> int:
    """Copy the real site, inject one defect per rule, and assert each rule
    reports it. A rule that does not fail on its defect fails the self-test."""
    if not (WEB / "site-manifest.json").is_file():
        print("self-test needs a built site; run python scripts/gen-site-data.py first")
        return 1
    work = ROOT / ".webcheck-self-test"
    failures: list[str] = []
    defects = {
        "manifest-coverage": ("extra.txt", "x"),
        "no-personal-paths": ("leak.txt", "see C:\\Users\\someone\\site"),
        "no-external-resources": (
            "external.html",
            '<script src="https://cdn.example/x.js"></script>',
        ),
        "no-polling": ("poll.js", "setInterval(() => {}, 1000);"),
        "unique-ids": ("dupes.html", '<div id="a"></div><div id="a"></div>'),
        "payload-budgets": ("skills/big.html", "<p>" + os.urandom(120_000).hex() + "</p>"),
        "catalog-links": ("catalog.html", "broken"),
        "metadata-sitemap": ("docs.html", "broken"),
        "metrics-parity": ("parity.html", '<span data-metric="skills">999</span>'),
        "claim-hygiene": ("claim.html", "Updated on every commit"),
    }
    try:
        for name, (relative, payload) in defects.items():
            if work.exists():
                shutil.rmtree(work)
            shutil.copytree(WEB, work)
            target = work / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if relative == "parity.html" and not (work / "metrics.js").is_file():
                (work / "metrics.js").write_text(
                    'window.AF_METRICS = {"skills": 41};\n', encoding="utf-8"
                )
            if relative == "catalog.html":
                text = (work / "catalog.html").read_text(encoding="utf-8")
                text = re.sub(r'href="/(skills|agents)/[^"]+"', 'href="/retired#x"', text)
                target.write_text(text, encoding="utf-8")
            elif relative == "docs.html":
                text = (work / "docs.html").read_text(encoding="utf-8")
                target.write_text(
                    text.replace("</main>", "<h1>extra</h1></main>"), encoding="utf-8"
                )
            else:
                target.write_text(payload, encoding="utf-8")
            results = dict(run_checks(work))
            if not results.get(name):
                failures.append(f"{name} did not detect its injected defect")
        if work.exists():
            shutil.rmtree(work)
    finally:
        if work.exists():
            shutil.rmtree(work)
    if failures:
        print("self-test FAILED:")
        for failure in failures:
            print("  " + failure)
        return 1
    print("self-test passed: every rule detects its injected defect")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the Agent Foundry web gate.")
    parser.add_argument(
        "--self-test", action="store_true", help="prove each rule fails on a defect"
    )
    parser.add_argument("--json", action="store_true", help="machine-readable summary")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if not (WEB / "index.html").is_file():
        print("web gate: no built site found in web/; run scripts/gen-site-data.py")
        return 1
    results = run_checks(WEB)
    failures = {name: problems for name, problems in results if problems}
    if args.json:
        print(json.dumps({"ok": not failures, "failures": failures}, indent=2))
    else:
        for name, problems in results:
            status = "FAIL" if problems else "ok"
            print(f"[{status}] {name}")
            for problem in problems:
                print("    " + problem)
    if failures:
        print(f"web gate failed: {len(failures)} named check(s) failed")
        return 1
    print("web gate passed: payload, links, metadata, claims, and manifest are current")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
