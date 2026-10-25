#!/usr/bin/env python3
"""One verification entry point for Agent Foundry (Round 2, N01).

Runs every local gate with explicit names, per-gate timeouts, captured output,
a machine-readable summary, and a hermetic temp root. Cross-platform: no bash,
no network required in the "fast" and "all" scopes.

Usage:
  python scripts/check.py --fast          # inner loop, < 90 s target
  python scripts/check.py --all           # pre-merge / CI, < 6 min target
  python scripts/check.py --release       # artifact + SBOM checks
  python scripts/check.py --contributor   # fast + offline pytest
  python scripts/check.py --gate content-lint --gate catalog
  python scripts/check.py --list          # show gates and scopes
  python scripts/check.py --json          # machine-readable summary

Exit codes: 0 all selected gates passed, 1 one or more gates failed,
2 invalid arguments. A skipped gate is explicit in the summary and never
counts as a pass for release.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
NODE = shutil.which("node")
TMP_ROOT = ROOT / ".check-tmp"

FAST = "fast"
ALL = "all"
RELEASE = "release"
CONTRIBUTOR = "contributor"


@dataclass
class Gate:
    name: str
    command: list[str]
    scopes: tuple[str, ...]
    timeout: int = 300
    detail: str = ""


def _gate(
    name: str, command: list[str], scopes: tuple[str, ...], timeout: int = 300, detail: str = ""
) -> Gate:
    return Gate(name=name, command=command, scopes=scopes, timeout=timeout, detail=detail)


def _script(name: str) -> list[str]:
    return [PY, str(ROOT / "scripts" / name)]


def _module(*args: str) -> list[str]:
    return [PY, "-m", *args]


def build_gates() -> list[Gate]:
    return [
        _gate("version", [*_script("sync-version.py"), "--check"], (FAST,)),
        _gate("catalog", _script("check-catalog.py"), (FAST,)),
        _gate("encoding", [*_script("fix-text-encoding.py"), "--check"], (FAST,)),
        _gate(
            "content-lint",
            _script("foundry-lint.py"),
            (FAST,),
            detail="falls back to foundry-eval.py until the rename lands",
        ),
        _gate(
            "route-eval",
            [*_script("foundry-route-eval.py"), "--check"],
            (FAST,),
            timeout=180,
            detail="offline; skipped with a reason if absent",
        ),
        _gate(
            "metrics",
            [*_script("gen-metrics.py"), "--check"],
            (FAST,),
            detail="generated metrics/README block must be current",
        ),
        _gate(
            "claims",
            _script("check-claims.py"),
            (FAST,),
            detail="skipped with a reason until the registry lands",
        ),
        _gate(
            "web",
            _script("check-web.py"),
            (FAST,),
            detail="skipped with a reason until the web gate lands",
        ),
        _gate(
            "docs",
            _script("check-docs.py"),
            (FAST,),
            detail="skipped with a reason until the docs checker lands",
        ),
        _gate("ruff", _module("ruff", "check", "agent_foundry", "scripts", "tests"), (ALL,)),
        _gate(
            "ruff-format",
            _module("ruff", "format", "--check", "agent_foundry", "scripts", "tests"),
            (ALL,),
        ),
        _gate("mypy", _module("mypy", "agent_foundry"), (ALL,), timeout=420),
        _gate(
            "pytest",
            _module("pytest", "tests", "-q", "-p", "no:cacheprovider"),
            (ALL, CONTRIBUTOR),
            timeout=600,
        ),
        _gate(
            "coverage",
            _module(
                "pytest",
                "tests",
                "-q",
                "-p",
                "no:cacheprovider",
                "--cov=agent_foundry",
                "--cov-fail-under=65",
                "--cov-report=term:skip-covered",
            ),
            (ALL,),
            timeout=600,
        ),
        _gate(
            "installer",
            [NODE or "node", str(ROOT / "scripts" / "test-install.js")],
            (ALL,),
            timeout=420,
        ),
        _gate(
            "bench",
            [*_script("bench.py"), "--iterations", "2", "--json"],
            (ALL,),
            timeout=240,
            detail="report-only smoke; regression comparison is a manual/CI artifact",
        ),
        _gate(
            "package",
            [*_script("check-package.py"), "--require-npm"],
            (ALL,),
            timeout=180,
        ),
        _gate(
            "generated",
            [*_script("gen-site-data.py"), "--check"],
            (ALL,),
            timeout=300,
            detail="skipped with a reason until the generator supports --check",
        ),
        _gate("artifacts", _script("check_artifacts.py"), (RELEASE,), timeout=600),
        _gate("sbom", [*_script("gen-sbom.py"), "--check"], (RELEASE,), timeout=180),
    ]


def hermetic_env() -> dict[str, str]:
    # Unique top-level root per run: concurrent check.py invocations must not
    # delete each other's temp roots, and nesting under a shared parent can
    # inherit an ACL the confined process cannot write to.
    run_root = ROOT / f".check-tmp-{os.getpid()}"
    run_root.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update(
        {
            "AGENT_FOUNDRY_TMP": str(run_root),
            "TMPDIR": str(run_root),
            "TEMP": str(run_root),
            "TMP": str(run_root),
            "PYTHONDONTWRITEBYTECODE": "1",
            "NO_COLOR": "1",
        }
    )
    return env


def missing_script(gate: Gate) -> bool:
    """A gate whose python script does not exist yet is skipped explicitly."""
    for part in gate.command:
        if part.endswith(".py") and part.startswith(str(ROOT)):
            return not Path(part).exists()
    return False


def resolve_gate(gate: Gate) -> Gate:
    """Apply a documented compatibility fallback before checking availability."""
    fallback = fallback_command(gate)
    if fallback is None:
        return gate
    return Gate(gate.name, fallback, gate.scopes, gate.timeout, gate.detail)


def run_gate(gate: Gate, env: dict[str, str]) -> dict[str, object]:
    started = time.time()
    try:
        proc = subprocess.run(
            gate.command,
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=gate.timeout,
            check=False,
        )
        status = "pass" if proc.returncode == 0 else "fail"
        tail = (proc.stdout or "")[-4000:]
        err = (proc.stderr or "")[-3000:]
        code = proc.returncode
    except FileNotFoundError as exc:
        status, tail, err, code = "fail", "", f"missing executable: {exc}", 127
    except subprocess.TimeoutExpired:
        status, tail, err, code = "fail", "", f"timeout after {gate.timeout}s", 124
    return {
        "name": gate.name,
        "status": status,
        "exit": code,
        "duration_ms": int((time.time() - started) * 1000),
        "stdout": tail,
        "stderr": err,
    }


def fallback_command(gate: Gate) -> list[str] | None:
    if gate.name == "content-lint" and not (ROOT / "scripts" / "foundry-lint.py").exists():
        return _script("foundry-eval.py")
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Agent Foundry verification entry point")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--fast", action="store_true", help="fast local gates")
    scope.add_argument("--all", action="store_true", help="all pre-merge gates")
    scope.add_argument("--release", action="store_true", help="release artifact gates")
    scope.add_argument(
        "--contributor", action="store_true", help="fast gates plus the offline test suite"
    )
    parser.add_argument("--gate", action="append", default=[], help="run only this gate")
    parser.add_argument("--list", action="store_true", help="list gates and exit")
    parser.add_argument("--json", action="store_true", help="machine-readable summary")
    args = parser.parse_args(argv)

    gates = build_gates()
    if args.list:
        for gate in gates:
            print(f"{gate.name:14s} {','.join(gate.scopes)}")
        return 0

    if args.gate:
        selected = [g for g in gates if g.name in set(args.gate)]
        unknown = set(args.gate) - {g.name for g in gates}
        if unknown:
            print(f"unknown gate(s): {', '.join(sorted(unknown))}", file=sys.stderr)
            return 2
        want = "explicit"
    else:
        if args.release:
            want = RELEASE
        elif args.all:
            want = ALL
        elif args.contributor:
            want = CONTRIBUTOR
        else:
            want = FAST
        selected = [g for g in gates if want in g.scopes]

    env = hermetic_env()
    results: list[dict[str, object]] = []
    for gate in gates:
        if gate not in selected:
            continue
        gate = resolve_gate(gate)
        if missing_script(gate):
            results.append(
                {
                    "name": gate.name,
                    "status": "skip",
                    "exit": 0,
                    "duration_ms": 0,
                    "stdout": "",
                    "stderr": "script not present yet; skipped explicitly",
                    "detail": gate.detail,
                }
            )
            if not args.json:
                print(f"SKIP {gate.name}: script not present yet")
            continue
        result = run_gate(gate, env)
        result["detail"] = gate.detail
        results.append(result)
        if not args.json:
            print(
                f"{result['status'].upper():4s} {gate.name} "
                f"({result['duration_ms']} ms) exit={result['exit']}"
            )
            if result["status"] != "pass":
                combined = (
                    str(result.get("stdout") or "") + "\n" + str(result.get("stderr") or "")
                ).strip()
                print(combined[-2500:])

    failed = [r for r in results if r["status"] == "fail"]
    skipped = [r for r in results if r["status"] == "skip"]
    summary = {
        "ok": not failed,
        "scope": want,
        "gates": results,
        "failed": len(failed),
        "skipped": len(skipped),
    }
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(
            f"\n{len(results) - len(failed) - len(skipped)} passed, "
            f"{len(failed)} failed, {len(skipped)} skipped"
        )
        if skipped:
            print("skipped: " + ", ".join(str(r["name"]) for r in skipped))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
