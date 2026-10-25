#!/usr/bin/env python3
"""Benchmark harness: measure startup, planning, indexing, MCP, and DB growth.

Every metric is reported as p50/p95 milliseconds with the environment that
produced it, and the whole report is JSON so a release tag can attach one
artifact. Nothing here is a claim until it is measured on the runner that will
be quoted: use --out to store the artifact and --baseline to compare against a
previous artifact from the same environment.

Usage:
  python scripts/bench.py --json
  python scripts/bench.py --iterations 10 --out bench/current.json
  python scripts/bench.py --baseline bench/previous.json --json
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPORT_VERSION = 1
DEFAULT_ITERATIONS = 5
# A baseline comparison only fails beyond this generous multiple: benchmark
# noise and loaded runners are real, and a gate must not be flaky.
REGRESSION_MULTIPLE = 2.0
# A ratio alone is meaningless for sub-millisecond metrics, so a regression also
# needs this absolute increase (same idea as the perf_stats gate).
REGRESSION_MIN_DELTA_MS = 25.0


def _now_ms() -> float:
    return time.perf_counter() * 1000.0


def _workdir(prefix: str = "af-bench-") -> Path:
    """A throwaway directory that confined Windows hosts can also manage.

    tempfile.TemporaryDirectory creates mode 0o700 directories, which some
    confined environments translate into an ACL the process cannot write to.
    Honor AGENT_FOUNDRY_TMP (set by scripts/check.py) and create the directory
    with platform-default permissions instead.
    """
    base = Path(os.environ.get("AGENT_FOUNDRY_TMP") or tempfile.gettempdir())
    base.mkdir(parents=True, exist_ok=True)
    for _ in range(100):
        candidate = base / f"{prefix}{os.getpid()}-{uuid.uuid4().hex[:8]}"
        try:
            candidate.mkdir()
            return candidate
        except FileExistsError:  # pragma: no cover - collision is near impossible
            continue
    raise RuntimeError(f"could not create a benchmark directory under {base}")


def _cleanup(directory: Path) -> None:
    with contextlib.suppress(OSError):
        shutil.rmtree(directory, ignore_errors=True)


def _percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = round((percentile / 100.0) * (len(ordered) - 1))
    index = min(max(index, 0), len(ordered) - 1)
    return round(ordered[index], 2)


def _distribution(samples: list[float]) -> dict[str, float | None]:
    return {
        "p50_ms": _percentile(samples, 50),
        "p95_ms": _percentile(samples, 95),
        "mean_ms": round(statistics.fmean(samples), 2) if samples else None,
        "samples": len(samples),
    }


def _loop(fn, iterations: int) -> list[float]:
    samples = []
    for _ in range(max(1, iterations)):
        start = _now_ms()
        fn()
        samples.append(_now_ms() - start)
    return samples


def _subprocess_ms(command: list[str]) -> float:
    start = _now_ms()
    subprocess.run(
        command,
        cwd=ROOT,
        capture_output=True,
        check=False,
        timeout=180,
    )
    return _now_ms() - start


def bench_cli_help(iterations: int) -> dict:
    command = [sys.executable, "-m", "agent_foundry.cli", "--help"]
    cold = _subprocess_ms(command)
    warm = _loop(lambda: _subprocess_ms(command), iterations)
    result = _distribution(warm)
    result["cold_ms"] = round(cold, 2)
    return result


def _temp_index(workdir: Path) -> Path:
    from agent_foundry.indexer import build_index, write_index

    index_path = workdir / "skills-index.json"
    write_index(build_index(ROOT / "skills"), index_path)
    return index_path


def bench_plan(index_path: Path, iterations: int) -> dict:
    from agent_foundry.config import Config
    from agent_foundry.indexer import read_index
    from agent_foundry.models import PlanRequest
    from agent_foundry.planner import plan as planner_run

    index = read_index(index_path)
    if index is None:
        raise RuntimeError("bench index could not be read")
    config = Config()
    prompts = [
        "design a REST API for payments",
        "verify this migration is safe",
        "write a launch post for the catalog",
        "audit this pull request for security issues",
    ]
    counter = {"i": 0}

    def one_plan() -> None:
        prompt = prompts[counter["i"] % len(prompts)]
        counter["i"] += 1
        planner_run(PlanRequest(prompt=prompt), index, config.planner)

    return _distribution(_loop(one_plan, iterations))


def bench_index(iterations: int) -> dict:
    from agent_foundry.indexer import build_index

    return _distribution(_loop(lambda: build_index(ROOT / "skills"), iterations))


def bench_mcp_roundtrip(index_path: Path, iterations: int) -> dict:
    from agent_foundry.config import Config
    from agent_foundry.mcp_server import McpServer

    config = Config()
    import dataclasses

    config = dataclasses.replace(
        config,
        core=dataclasses.replace(config.core, index_path=str(index_path)),
    )
    server = McpServer(config, db_path=index_path.parent / "bench-log.db")
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    return _distribution(_loop(lambda: server.handle(message), iterations))


def bench_db_growth(rows: int) -> dict:
    from agent_foundry.logging_db import init_db, log_execution

    directory = _workdir("af-bench-db-")
    try:
        db_path = directory / "bench.db"
        init_db(db_path)
        start = db_path.stat().st_size
        for _row in range(max(1, rows)):
            log_execution(
                db_path,
                skill_id="bench",
                prompt="bench",
                output="",
                tokens_used=1,
                duration_seconds=0.001,
                success=True,
            )
        size = db_path.stat().st_size
    finally:
        _cleanup(directory)
    return {
        "rows": rows,
        "db_bytes": size,
        "bytes_per_row": round((size - start) / max(1, rows), 1),
    }


def environment() -> dict:
    return {
        "python": platform.python_version(),
        "platform": sys.platform,
        "machine": platform.machine(),
        "processor": platform.processor() or "unknown",
        "node_used": False,
    }


def measure(iterations: int, db_rows: int) -> dict:
    directory = _workdir("af-bench-index-")
    try:
        index_path = _temp_index(directory)
        metrics = {
            "cli_help": bench_cli_help(iterations),
            "plan": bench_plan(index_path, max(iterations, 10)),
            "index_build": bench_index(iterations),
            "mcp_roundtrip": bench_mcp_roundtrip(index_path, max(iterations * 4, 20)),
            "db_growth": bench_db_growth(db_rows),
        }
    finally:
        _cleanup(directory)
    return {
        "report_version": REPORT_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "environment": environment(),
        "iterations": iterations,
        "metrics": metrics,
    }


def compare_with_baseline(report: dict, baseline: dict) -> tuple[list[dict], list[str]]:
    """Return (regressions, notes) for identical environments only."""
    notes: list[str] = []
    if report.get("environment") != baseline.get("environment"):
        notes.append("environment differs; not comparing")
        return [], notes
    regressions = []
    for group, baseline_metrics in (baseline.get("metrics") or {}).items():
        current_metrics = (report.get("metrics") or {}).get(group) or {}
        for metric in ("p50_ms", "p95_ms", "cold_ms"):
            before = baseline_metrics.get(metric)
            after = current_metrics.get(metric)
            if not before or not after:
                continue
            ratio = float(after) / float(before)
            delta = float(after) - float(before)
            if ratio > REGRESSION_MULTIPLE and delta >= REGRESSION_MIN_DELTA_MS:
                regressions.append(
                    {
                        "metric": f"{group}.{metric}",
                        "baseline": before,
                        "current": after,
                        "ratio": round(ratio, 3),
                        "delta_ms": round(delta, 2),
                    }
                )
    return regressions, notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Agent Foundry benchmark harness")
    parser.add_argument(
        "--iterations", type=int, default=DEFAULT_ITERATIONS, help="Repeats per metric"
    )
    parser.add_argument(
        "--db-rows", type=int, default=200, help="Rows written for the DB growth metric"
    )
    parser.add_argument("--json", action="store_true", help="JSON output (default)")
    parser.add_argument("--out", default=None, help="Write the report artifact here")
    parser.add_argument(
        "--baseline", default=None, help="Compare against a previous report artifact"
    )
    args = parser.parse_args(argv)

    report = measure(max(1, args.iterations), max(1, args.db_rows))

    exit_code = 0
    if args.baseline:
        baseline_path = Path(args.baseline)
        try:
            baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            report["baseline"] = {
                "status": "invalid",
                "reason": f"{baseline_path}: {exc}",
            }
            exit_code = 2
        else:
            regressions, notes = compare_with_baseline(report, baseline)
            report["baseline"] = {
                "path": str(baseline_path),
                "status": "regressions" if regressions else "pass",
                "regressions": regressions,
                "notes": notes,
            }
            if regressions:
                exit_code = 1

    text = json.dumps(report, indent=2, sort_keys=True)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")
    print(text)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
