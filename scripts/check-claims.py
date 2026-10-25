#!/usr/bin/env python3
"""Check the public claim registry and scan public surfaces for unregistered numbers (N20).

Every public numeric or absolute claim in the declared surfaces must be one of:

  generated  produced from live sources by scripts/gen-metrics.py
  verified   listed with a producer, measurement date, revision, and caveat
  remove     a known false or unproducible claim that must disappear

Usage:
  python scripts/check-claims.py                    # check mode, exit 1 on failure
  python scripts/check-claims.py --json             # machine-readable result
  python scripts/check-claims.py --list-replacements
  python scripts/check-claims.py --paths README.md  # restrict surfaces (fixtures)

Exit codes: 0 ok, 1 claim failure, 2 invalid arguments or configuration.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLAIMS_PATH = ROOT / "data" / "claims.json"
METRICS_JS = ROOT / "web" / "metrics.js"
START_MARKER = "<!-- metrics:start -->"
END_MARKER = "<!-- metrics:end -->"
DEFAULT_EXPIRY_DAYS = 365
REQUIRED_FIELDS = (
    "id",
    "statement",
    "status",
    "producer",
    "artifact",
    "measured_at",
    "revision",
    "caveat",
)
STATUSES = ("generated", "verified", "remove")
DATA_METRIC_RE = re.compile(r'<[^>]*?data-metric="([a-z][a-z0-9_]*)"[^>]*?>([^<]*)<', re.IGNORECASE)


def load_registry(path: Path = CLAIMS_PATH) -> dict:
    if not path.is_file():
        print(f"error: claims registry not found: {path}", file=sys.stderr)
        raise SystemExit(2)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"error: invalid claims JSON: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    if data.get("schema_version") != 1:
        print("error: claims schema_version must be 1", file=sys.stderr)
        raise SystemExit(2)
    return data


def read_metrics() -> dict | None:
    if not METRICS_JS.is_file():
        return None
    text = METRICS_JS.read_text(encoding="utf-8")
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def metrics_map(payload: dict) -> dict:
    values = {key: value for key, value in payload.items() if key != "gates"}
    values["gates_count"] = len(payload.get("gates", []))
    values["gates"] = len(payload.get("gates", []))
    return values


def strip_markers(text: str) -> str:
    start, end = text.find(START_MARKER), text.find(END_MARKER)
    if start == -1 or end <= start:
        return text
    return text[:start] + " " + text[end + len(END_MARKER) :]


def strip_scripts(text: str) -> str:
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.DOTALL)
    text = re.sub(r"<script\b.*?</script\s*>", " ", text, flags=re.DOTALL | re.I)
    return re.sub(r"<style\b.*?</style\s*>", " ", text, flags=re.DOTALL | re.I)


def visible_text(path: Path, text: str) -> str:
    text = strip_markers(text)
    if path.suffix.lower() in (".html", ".htm"):
        text = strip_scripts(text)
        text = DATA_METRIC_RE.sub(" ", text)
        text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    else:
        text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
        text = re.sub(r"`[^`\n]*`", " ", text)
        text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
        text = re.sub(r"<!--.*?-->", " ", text, flags=re.DOTALL)
    return " ".join(text.split())


def overlaps(span: tuple[int, int], spans: list[tuple[int, int]]) -> bool:
    return any(span[0] < other[1] and other[0] < span[1] for other in spans)


def compile_all(patterns: list, where: str, errors: list[str]) -> list[re.Pattern]:
    compiled: list[re.Pattern] = []
    for pattern in patterns:
        try:
            compiled.append(re.compile(pattern, re.IGNORECASE))
        except re.error as exc:
            errors.append(f"{where}: invalid pattern {pattern!r}: {exc}")
    return compiled


def expand_surfaces(surfaces: list) -> list[str]:
    expanded: list[str] = []
    for surface in surfaces:
        name = str(surface)
        if any(char in name for char in "*?["):
            for match in sorted(ROOT.glob(name)):
                if match.is_file():
                    expanded.append(match.relative_to(ROOT).as_posix())
        else:
            expanded.append(name)
    return expanded


def producer_errors(producer: str) -> list[str]:
    if not isinstance(producer, str) or ":" not in producer:
        return ["producer must be 'file:...', 'fs:...', or 'cmd:...'"]
    kind, _, target = producer.partition(":")
    target = target.strip()
    if kind in ("file", "artifact", "fs"):
        return [] if (ROOT / target).exists() else [f"producer path missing: {target}"]
    if kind == "cmd":
        scripts = re.findall(r"[A-Za-z0-9_./-]+\.(?:py|js|sh)", target)
        if not scripts:
            return [f"cmd producer has no tracked script: {target!r}"]
        return [
            f"producer script missing: {item}" for item in scripts if not (ROOT / item).exists()
        ]
    return [f"unknown producer kind {kind!r}"]


def parse_date(value: str) -> date | None:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def validate_registry(registry: dict, values: dict) -> list[str]:
    errors: list[str] = []
    entries = registry.get("entries", [])
    if not isinstance(entries, list) or not entries:
        return ["registry has no entries"]
    surfaces = registry.get("surfaces", [])
    if not isinstance(surfaces, list) or not surfaces:
        errors.append("registry declares no surfaces")
    else:
        errors.extend(
            f"declared surface missing: {surface}"
            for surface in surfaces
            if not expand_surfaces([surface])
        )
    today = date.today()
    seen: set[str] = set()
    for entry in entries:
        entry_id = str(entry.get("id", "?"))
        where = f"claim {entry_id}"
        missing = [field for field in REQUIRED_FIELDS if field not in entry]
        if missing:
            errors.append(f"{where}: missing fields: {', '.join(missing)}")
            continue
        if entry_id in seen:
            errors.append(f"{where}: duplicate id")
        seen.add(entry_id)
        status = entry["status"]
        if status not in STATUSES:
            errors.append(f"{where}: status must be one of {STATUSES}")
            continue
        errors.extend(f"{where}: {err}" for err in producer_errors(entry["producer"]))
        artifact = entry.get("artifact")
        if artifact is not None and not (ROOT / str(artifact)).exists():
            errors.append(f"{where}: artifact missing: {artifact}")
        compile_all(entry.get("patterns", []), where, errors)
        locations = entry.get("locations", [])
        if not isinstance(locations, list):
            errors.append(f"{where}: locations must be a list")
            locations = []
        for location in locations:
            if not (ROOT / str(location)).is_file():
                errors.append(f"{where}: location missing: {location}")
        if status == "generated":
            if entry.get("metrics_key") not in values:
                errors.append(f"{where}: generated claim needs a known metrics_key")
            if entry.get("measured_at") != "generated":
                errors.append(f"{where}: generated claims use measured_at='generated'")
            if entry.get("revision") != "generated":
                errors.append(f"{where}: generated claims use revision='generated'")
        else:
            measured = parse_date(str(entry.get("measured_at", "")))
            if measured is None:
                errors.append(f"{where}: measured_at must be YYYY-MM-DD")
            elif status == "verified":
                limit = int(entry.get("expires_after_days", DEFAULT_EXPIRY_DAYS))
                age = (today - measured).days
                if age > limit:
                    errors.append(
                        f"{where}: expired ({age} days old, limit {limit}); "
                        "re-measure or remove the claim"
                    )
            revision = str(entry.get("revision", "")).strip()
            if not revision or revision == "generated":
                errors.append(f"{where}: revision must record the verifying commit")
    return errors


def check(registry: dict, payload: dict | None, *, paths: list[str] | None = None) -> dict:
    failures: list[str] = []
    replacements: list[dict] = []
    values = metrics_map(payload) if payload else {}
    failures.extend(validate_registry(registry, values))
    if payload is None:
        failures.append(
            "web/metrics.js is missing or unreadable; run: python scripts/gen-metrics.py"
        )
    surfaces = expand_surfaces(paths if paths is not None else registry.get("surfaces", []))
    claim_patterns = compile_all(registry.get("claim_patterns", []), "claim_patterns", failures)
    ignore_patterns = compile_all(registry.get("ignore_patterns", []), "ignore_patterns", failures)
    compiled_entries = [
        (
            entry,
            compile_all(entry.get("patterns", []), str(entry.get("id")), failures),
        )
        for entry in registry.get("entries", [])
    ]
    texts: dict[str, tuple[str, str]] = {}
    for surface in surfaces:
        path = ROOT / surface
        if not path.is_file():
            failures.append(f"surface missing: {surface}")
            continue
        raw = path.read_text(encoding="utf-8")
        texts[surface] = (strip_markers(raw), visible_text(path, raw))

    def span_key(entry: dict) -> str | None:
        key = entry.get("metrics_key")
        return "gates" if key == "gates_count" else key

    for surface, (raw, _visible_text) in texts.items():
        for key, shown_text in DATA_METRIC_RE.findall(raw):
            if key not in values:
                failures.append(
                    f"unknown data-metric key {key!r} in {surface}; add it to gen-metrics.py"
                )
                continue
            shown = shown_text.strip().replace(",", "").replace("%", "").strip()
            if str(values[key]) != shown:
                failures.append(
                    f"data-metric={key!r} shows {shown_text!r} but metrics.js says "
                    f"{values[key]!r} in {surface}"
                )

    for entry, patterns in compiled_entries:
        status = entry.get("status")
        if status not in ("generated", "verified"):
            continue
        entry_id = str(entry.get("id", "?"))
        key = span_key(entry)
        expected = (
            values.get(entry.get("metrics_key")) if status == "generated" else entry.get("value")
        )
        for location in entry.get("locations", []):
            if str(location) not in texts:
                continue
            raw, visible = texts[str(location)]
            span_ok = False
            if status == "generated" and key:
                for found_key, found_text in DATA_METRIC_RE.findall(raw):
                    if found_key != key:
                        continue
                    span_ok = True
                    shown = found_text.strip().replace(",", "").replace("%", "")
                    if str(expected).strip() != shown:
                        failures.append(
                            f"{entry_id}: data-metric={key!r} shows {found_text!r} but "
                            f"metrics.js says {expected!r} in {location}"
                        )
            if span_ok:
                continue
            matched = False
            for pattern in patterns:
                for text in (raw, visible):
                    for match in pattern.finditer(text):
                        matched = True
                        groups = [g for g in match.groups() if g is not None]
                        if groups and str(expected) != "-".join(groups):
                            failures.append(
                                f"{entry_id}: stale value {'-'.join(groups)!r} "
                                f"(expected {expected!r}) in {location}"
                            )
            if not matched:
                if status == "generated":
                    failures.append(
                        f"{entry_id}: no generated value found in {location}; "
                        f"use data-metric={key!r} or fix the literal"
                    )
                else:
                    failures.append(f"{entry_id}: verified claim pattern not found in {location}")

    for entry, patterns in compiled_entries:
        if entry.get("status") != "remove":
            continue
        entry_id = str(entry.get("id", "?"))
        for surface, (raw, visible) in texts.items():
            for pattern in patterns:
                hits = [m.group(0) for m in pattern.finditer(visible)]
                if any(tok in pattern.pattern for tok in ("data-", "%20", "badge/")):
                    hits.extend(m.group(0) for m in pattern.finditer(raw))
                for hit in hits:
                    failures.append(
                        f"{entry_id}: claim must be removed from {surface}: {hit.strip()[:100]!r}"
                    )

    for surface, (_raw, visible) in texts.items():
        coverage: list[tuple[int, int]] = []
        for _entry, patterns in compiled_entries:
            for pattern in patterns:
                coverage.extend(m.span() for m in pattern.finditer(visible))
        for pattern in ignore_patterns:
            coverage.extend(m.span() for m in pattern.finditer(visible))
        reported: set[str] = set()
        for claim_pattern in claim_patterns:
            for match in claim_pattern.finditer(visible):
                if overlaps(match.span(), coverage):
                    continue
                snippet = match.group(0).strip()
                if snippet in reported:
                    continue
                reported.add(snippet)
                failures.append(
                    f"unregistered number claim in {surface}: {snippet[:100]!r} "
                    "(add a registry entry or generate it)"
                )
        for entry, patterns in compiled_entries:
            if entry.get("status") not in ("generated", "verified"):
                continue
            expected = (
                values.get(entry.get("metrics_key"))
                if entry.get("status") == "generated"
                else entry.get("value")
            )
            for pattern in patterns:
                for match in pattern.finditer(visible):
                    groups = [g for g in match.groups() if g is not None]
                    if groups and expected is not None and str(expected) != "-".join(groups):
                        failures.append(
                            f"{entry.get('id')}: value {'-'.join(groups)!r} in {surface} "
                            f"does not match registry value {expected!r}"
                        )

    for entry, patterns in compiled_entries:
        if entry.get("status") != "generated":
            continue
        key = span_key(entry)
        expected = values.get(entry.get("metrics_key"))
        for location in entry.get("locations", []):
            if not str(location).startswith("web/"):
                continue
            current: list[str] = []
            if str(location) in texts:
                raw, _ = texts[str(location)]
                for pattern in patterns:
                    current.extend(m.group(0) for m in pattern.finditer(raw))
            replacements.append(
                {
                    "claim": entry.get("id"),
                    "metrics_key": key,
                    "location": str(location),
                    "expected": expected,
                    "current": sorted(set(current))[:5],
                }
            )
    return {"failures": failures, "replacements": replacements}


def print_replacements(replacements: list[dict]) -> None:
    print("Generated-claim replacement list for the web stream")
    print("| Page | Claim key | Expected | Current literals |")
    print("|---|---|---|---|")
    for row in sorted(replacements, key=lambda item: (item["location"], item["claim"])):
        current = ", ".join(row["current"]) if row["current"] else "(not found)"
        print(f"| {row['location']} | {row['metrics_key']} | {row['expected']} | {current} |")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the public claim registry.")
    parser.add_argument("--json", action="store_true", help="machine-readable result")
    parser.add_argument(
        "--list-replacements",
        action="store_true",
        help="print the generated-claim replacement list and exit 0",
    )
    parser.add_argument(
        "--paths", nargs="+", default=None, help="restrict surfaces (fixtures/tests)"
    )
    parser.add_argument("--registry", type=Path, default=CLAIMS_PATH)
    args = parser.parse_args(argv)
    registry = load_registry(args.registry)
    payload = read_metrics()
    result = check(registry, payload, paths=args.paths)
    if args.json:
        print(json.dumps(result, indent=2))
    elif args.list_replacements:
        print_replacements(result["replacements"])
        return 0
    elif result["failures"]:
        print(f"claim check failed ({len(result['failures'])} issue(s)):")
        for failure in result["failures"]:
            print(f"  - {failure}")
    else:
        print(
            f"claim check passed: {len(registry.get('entries', []))} entries, "
            f"{len(registry.get('surfaces', []))} surfaces"
        )
    return 1 if result["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
