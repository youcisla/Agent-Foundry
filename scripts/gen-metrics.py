#!/usr/bin/env python3
"""Generate web/metrics.js and the README metrics block from live sources (N20).

Every value is produced from a tracked source: package.json, the skills and
agents trees, scripts/install.js, the Click command tree, the daemon routes,
scripts/check.py gate definitions, and the committed routing baseline. Nothing
here is hand-maintained.

Usage:
  python scripts/gen-metrics.py             # rewrite web/metrics.js + README block
  python scripts/gen-metrics.py --check     # exit 1 when either output is stale
  python scripts/gen-metrics.py --json      # print the metrics payload

The generated_at and revision fields identify the last generation run. The
--check mode compares values only (not those two provenance fields) so a new
commit does not report every output as stale.
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

METRICS_JS = ROOT / "web" / "metrics.js"
README = ROOT / "README.md"
PACKAGE_JSON = ROOT / "package.json"
INSTALL_JS = ROOT / "scripts" / "install.js"
CHECK_PY = ROOT / "scripts" / "check.py"
BASELINE = ROOT / "evals" / "routing" / "baseline.json"
START_MARKER = "<!-- metrics:start -->"
END_MARKER = "<!-- metrics:end -->"
SCHEMA_VERSION = 1
VOLATILE_KEYS = ("generated_at", "revision")
REQUIRED_KEYS = (
    "version",
    "skills",
    "core",
    "optional",
    "agents",
    "adapters",
    "commands",
    "http_endpoints",
    "routing_top1",
    "routing_top3",
    "gates",
)


def _git_revision() -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return proc.stdout.strip() or "unknown"


def package_version() -> str:
    data = json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))
    version = data.get("version")
    if not isinstance(version, str) or not version:
        raise ValueError("package.json has no version")
    return version


def skill_counts() -> tuple[int, int]:
    skills = ROOT / "skills"
    core = sum(1 for path in (skills / "core").glob("*/SKILL.md") if path.is_file())
    optional = sum(1 for path in (skills / "optional").glob("*/SKILL.md") if path.is_file())
    if core + optional == 0:
        raise ValueError("no skills found under skills/")
    return core, optional


def agent_count() -> int:
    agents = [path for path in (ROOT / "agents").glob("*/AGENT.md") if path.is_file()]
    if not agents:
        raise ValueError("no agents found under agents/")
    return len(agents)


def adapter_counts() -> tuple[int, int]:
    """Count the installer matrix without running Node: parse the HARNESSES map."""
    text = INSTALL_JS.read_text(encoding="utf-8")
    start = text.index("const HARNESSES = {")
    block = text[start:]
    total = 0
    tested = 0
    for line in block.splitlines()[1:]:
        if line.startswith("};"):
            break
        match = re.match(r"^  '([a-z0-9-]+)': \{$", line)
        if match:
            total += 1
        elif re.match(r"^    status: 'tested'", line):
            tested += 1
    if total == 0:
        raise ValueError("could not parse the installer harness matrix")
    return total, tested


def command_count() -> int:
    """Count Click commands through the real command tree."""
    from agent_foundry.cli import cli

    commands = getattr(cli, "commands", None)
    if not commands:
        raise ValueError("agent_foundry.cli has no Click command tree")
    return len(commands)


def http_endpoint_count() -> int:
    """Count FastAPI route decorators in the daemon without importing it."""
    tree = ast.parse((ROOT / "agent_foundry" / "daemon.py").read_text(encoding="utf-8"))
    methods = {"get", "post", "put", "delete", "patch", "options", "head"}
    count = 0
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call):
                continue
            func = decorator.func
            if isinstance(func, ast.Attribute) and func.attr in methods:
                count += 1
    if count == 0:
        raise ValueError("no FastAPI route decorators found in daemon.py")
    return count


def gate_list() -> list[dict]:
    """Read the named gates from scripts/check.py when it exists."""
    if not CHECK_PY.is_file():
        return []
    spec = importlib.util.spec_from_file_location("foundry_check_metrics", CHECK_PY)
    if spec is None or spec.loader is None:
        return []
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    gates = []
    for gate in module.build_gates():
        gates.append({"name": gate.name, "scope": ",".join(gate.scopes)})
    return gates


def routing_metrics() -> tuple[float, float]:
    if not BASELINE.is_file():
        raise ValueError(f"routing baseline is missing: {BASELINE}")
    data = json.loads(BASELINE.read_text(encoding="utf-8"))
    metrics = data.get("metrics", {}).get("all", {})
    top1 = metrics.get("top1_rate")
    top3 = metrics.get("top3_rate")
    if not isinstance(top1, (int, float)) or not isinstance(top3, (int, float)):
        raise ValueError("routing baseline has no all-split top1_rate/top3_rate")
    return round(float(top1) * 100, 1), round(float(top3) * 100, 1)


def collect_payload() -> dict:
    core, optional = skill_counts()
    adapters, tested = adapter_counts()
    if tested != adapters:
        raise ValueError(
            f"installer matrix has {tested} tested adapters out of {adapters}; "
            "the public adapter count would overstate coverage"
        )
    top1, top3 = routing_metrics()
    gates = gate_list()
    if not gates:
        raise ValueError("scripts/check.py is missing; cannot produce the gate list")
    payload = {
        "schema_version": SCHEMA_VERSION,
        "version": package_version(),
        "skills": core + optional,
        "core": core,
        "optional": optional,
        "agents": agent_count(),
        "adapters": adapters,
        "commands": command_count(),
        "http_endpoints": http_endpoint_count(),
        "routing_top1": top1,
        "routing_top3": top3,
        "gates": gates,
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "revision": _git_revision(),
    }
    return payload


def stable_payload(payload: dict) -> dict:
    return {key: value for key, value in payload.items() if key not in VOLATILE_KEYS}


def render_metrics_js(payload: dict) -> str:
    body = json.dumps(payload, indent=2)
    return (
        "// Generated by scripts/gen-metrics.py - do not edit by hand.\n"
        "// Regenerate: python scripts/gen-metrics.py\n"
        "// Verify:     python scripts/gen-metrics.py --check\n"
        f"window.AF_METRICS = {body};\n"
    )


def _format_value(payload: dict, row: str) -> str:
    if row == "skills":
        return f"{payload['skills']} ({payload['core']} core + {payload['optional']} optional)"
    if row == "routing_top1":
        return f"{payload['routing_top1']}%"
    if row == "routing_top3":
        return f"{payload['routing_top3']}%"
    if row == "gates":
        return f"{len(payload['gates'])} named gates"
    return str(payload[row])


def render_readme_block(payload: dict) -> str:
    rows = (
        ("version", "package.json"),
        ("skills", "skills/ (filesystem)"),
        ("agents", "agents/ (filesystem)"),
        ("adapters", "scripts/install.js"),
        ("commands", "agent_foundry/cli.py (Click tree)"),
        ("http_endpoints", "agent_foundry/daemon.py (routes)"),
        ("routing_top1", "evals/routing/baseline.json"),
        ("routing_top3", "evals/routing/baseline.json"),
        ("gates", "scripts/check.py"),
    )
    lines = [
        START_MARKER,
        "<!-- Generated by scripts/gen-metrics.py - do not edit by hand. -->",
        "",
        "| Metric | Value | Source |",
        "|---|---|---|",
    ]
    for row, source in rows:
        lines.append(
            f"| {row.replace('_', ' ').title()} | {_format_value(payload, row)} | `{source}` |"
        )
    lines.extend(
        [
            "",
            (
                f"**{payload['core']} core + {payload['optional']} optional = "
                f"{payload['skills']} skills**"
            ),
            "",
            "Provenance (`generated_at`, `revision`) lives in `web/metrics.js`.",
            END_MARKER,
        ]
    )
    return "\n".join(lines)


def replace_readme_block(readme_text: str, block: str) -> str:
    start = readme_text.find(START_MARKER)
    end = readme_text.find(END_MARKER)
    if start == -1 or end == -1 or end < start:
        raise ValueError(f"README.md is missing the {START_MARKER} / {END_MARKER} markers")
    return readme_text[:start] + block + readme_text[end + len(END_MARKER) :]


def read_metrics_js() -> dict | None:
    if not METRICS_JS.is_file():
        return None
    text = METRICS_JS.read_text(encoding="utf-8")
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end < start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def stale_diffs(expected: dict, actual: dict | None) -> list[str]:
    if actual is None:
        return ["web/metrics.js is missing or unreadable"]
    diffs: list[str] = []
    for key in REQUIRED_KEYS:
        if key not in actual:
            diffs.append(f"web/metrics.js is missing key {key!r}")
            continue
        if key == "gates":
            if actual.get("gates") != expected.get("gates"):
                diffs.append("web/metrics.js gate list is stale")
            continue
        if actual.get(key) != expected.get(key):
            diffs.append(f"web/metrics.js {key}: {actual.get(key)!r} != {expected.get(key)!r}")
    return diffs


def check_outputs(payload: dict) -> list[str]:
    problems = stale_diffs(stable_payload(payload), read_metrics_js())
    if not README.is_file():
        problems.append("README.md is missing")
        return problems
    current = README.read_text(encoding="utf-8")
    try:
        expected_block = render_readme_block(payload)
        rebuilt = replace_readme_block(current, expected_block)
    except ValueError as exc:
        problems.append(str(exc))
        return problems
    if rebuilt != current:
        problems.append("README.md metrics block is stale; run: python scripts/gen-metrics.py")
    return problems


def write_outputs(payload: dict) -> None:
    METRICS_JS.parent.mkdir(parents=True, exist_ok=True)
    METRICS_JS.write_text(render_metrics_js(payload), encoding="utf-8")
    readme_text = README.read_text(encoding="utf-8")
    README.write_text(
        replace_readme_block(readme_text, render_readme_block(payload)),
        encoding="utf-8",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate or verify public metrics.")
    parser.add_argument("--check", action="store_true", help="fail when outputs are stale")
    parser.add_argument("--json", action="store_true", help="print the metrics payload")
    args = parser.parse_args(argv)

    try:
        payload = collect_payload()
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(payload, indent=2))
        return 0

    if args.check:
        problems = check_outputs(payload)
        if problems:
            print("metrics check failed:")
            for problem in problems:
                print(f"  - {problem}")
            return 1
        print("metrics check passed: web/metrics.js and README block are current")
        return 0

    write_outputs(payload)
    print(
        "metrics written: web/metrics.js and README block "
        f"(version {payload['version']}, {payload['skills']} skills, "
        f"{payload['commands']} commands, {len(payload['gates'])} gates)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
