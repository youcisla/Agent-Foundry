#!/usr/bin/env python3
"""Benchmark gate over measured perf_stats, with explicit evidence identity.

Regression requires BOTH a ratio above 1.05 and an absolute delta of at least
0.8 ms, so noise on fast calls cannot fail the gate.

Critical rule: this gate never passes without evidence. A missing baseline, a
malformed baseline, an identity mismatch, or too few samples is a refusal
(exit 2/3), not a pass. Behavior changes in perf_cache can only be called a
regression when the baseline describes the same environment, revision, model,
and cohort, and when enough samples back each row.
"""

from __future__ import annotations

import argparse
import json
import platform
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

RATIO_THRESHOLD = 1.05
DELTA_THRESHOLD_MS = 0.8
FORMAT_VERSION = 2
DEFAULT_MIN_SAMPLES = 3
IDENTITY_KEYS = ("environment", "revision", "model", "cohort")

# Exit codes: 0 pass, 1 regressions, 2 invalid evidence/baseline, 3 insufficient.
EXIT_OK = 0
EXIT_REGRESSION = 1
EXIT_INVALID = 2
EXIT_INSUFFICIENT = 3


def default_environment() -> str:
    return (
        f"{sys.platform}-{platform.machine().lower()}-"
        f"py{sys.version_info.major}.{sys.version_info.minor}"
    )


def load_rows(db: Path) -> dict[str, dict]:
    if not db.exists():
        return {}
    conn = sqlite3.connect(str(db))
    try:
        rows = conn.execute(
            """SELECT model, skill_id, load_bucket, samples_ok, avg_ms_ok,
                      avg_ms_fail, avg_cost_usd, updated
               FROM perf_stats WHERE samples_ok > 0"""
        ).fetchall()
    finally:
        conn.close()
    out = {}
    for model, skill, bucket, n, ms, ms_fail, cost, updated in rows:
        key = f"{model}|{skill}|{bucket}"
        out[key] = {
            "model": model,
            "skill_id": skill,
            "load_bucket": bucket,
            "samples_ok": n,
            "avg_ms_ok": ms,
            "avg_ms_fail": ms_fail,
            "avg_cost_usd": cost,
            "updated": updated,
        }
    return out


def load_baseline(path: Path) -> tuple[dict, dict, str | None]:
    """Return (rows, meta, error). Legacy flat baselines are still readable."""
    if not path.exists():
        return {}, {}, "missing"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {}, {}, f"malformed: {exc}"
    if not isinstance(data, dict):
        return {}, {}, "malformed: expected a JSON object"
    meta = data.get("_meta")
    meta = meta if isinstance(meta, dict) else {}
    rows = {key: value for key, value in data.items() if key != "_meta"}
    for key, value in rows.items():
        if not isinstance(value, dict):
            return {}, {}, f"malformed row: {key}"
    return rows, meta, None


def compare(current: dict[str, dict], baseline: dict[str, dict]) -> list[dict]:
    regressions = []
    for key, cur in current.items():
        old = baseline.get(key)
        if not old:
            continue
        before = float(old.get("avg_ms_ok") or 0)
        after = float(cur.get("avg_ms_ok") or 0)
        if before <= 0:
            continue
        ratio = after / before
        delta = after - before
        if ratio > RATIO_THRESHOLD and delta >= DELTA_THRESHOLD_MS:
            regressions.append(
                {
                    "key": key,
                    "baseline_ms": before,
                    "current_ms": after,
                    "ratio": round(ratio, 4),
                    "delta_ms": round(delta, 3),
                }
            )
    return regressions


def build_identity(args: argparse.Namespace) -> dict:
    return {
        "environment": args.environment or default_environment(),
        "revision": args.revision or "",
        "model": args.model or "",
        "cohort": args.cohort or "",
    }


def identity_mismatches(identity: dict, meta: dict) -> list[str]:
    """Only compare identity fields both sides actually recorded."""
    mismatches = []
    for key in IDENTITY_KEYS:
        recorded = str(meta.get(key) or "")
        current = str(identity.get(key) or "")
        if recorded and current and recorded != current:
            mismatches.append(f"{key}: baseline={recorded!r} current={current!r}")
    return mismatches


def write_baseline(path: Path, rows: dict, identity: dict, min_samples: int) -> None:
    payload: dict = {
        "_meta": {
            "format": FORMAT_VERSION,
            "generated": datetime.now(timezone.utc).isoformat(),
            "min_samples": min_samples,
            **identity,
        }
    }
    payload.update(rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def summarize(
    *,
    status: str,
    identity: dict,
    rows: int,
    compared: int,
    regressions: list[dict],
    reason: str | None = None,
) -> dict:
    payload = {
        "report_version": FORMAT_VERSION,
        "status": status,
        "identity": identity,
        "rows": rows,
        "compared": compared,
        "regressions": regressions,
    }
    if reason:
        payload["reason"] = reason
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Agent Foundry benchmark gate")
    parser.add_argument(
        "--db", default=str(Path.home() / ".config" / "agent-foundry" / "executions.db")
    )
    parser.add_argument("--baseline", default="tests/perf_baseline.json")
    parser.add_argument("--jsonl", default=None, help="Write current rows as JSONL")
    parser.add_argument("--refresh-baseline", action="store_true")
    parser.add_argument(
        "--environment",
        default=None,
        help="Environment identity (default: auto-detected platform)",
    )
    parser.add_argument("--revision", default=None, help="Code revision identity")
    parser.add_argument("--model", default=None, help="Model identity")
    parser.add_argument("--cohort", default=None, help="Workload cohort identity")
    parser.add_argument(
        "--min-samples",
        type=int,
        default=DEFAULT_MIN_SAMPLES,
        help=f"Rows with fewer successful samples are ignored (default {DEFAULT_MIN_SAMPLES})",
    )
    parser.add_argument(
        "--allow-identity-change",
        action="store_true",
        help="Compare anyway when identity differs; prints a warning",
    )
    parser.add_argument("--fail-mode", choices=("exit", "warn", "ignore"), default="exit")
    args = parser.parse_args(argv)

    db = Path(args.db).expanduser()
    baseline_path = Path(args.baseline)
    identity = build_identity(args)
    min_samples = max(1, int(args.min_samples))
    current_all = load_rows(db)

    if args.jsonl:
        out = Path(args.jsonl)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8") as handle:
            for row in current_all.values():
                handle.write(json.dumps(row, sort_keys=True) + "\n")

    if args.refresh_baseline:
        if not current_all:
            print(
                json.dumps(
                    summarize(
                        status="insufficient-evidence",
                        identity=identity,
                        rows=0,
                        compared=0,
                        regressions=[],
                        reason="no perf_stats rows to record",
                    ),
                    indent=2,
                )
            )
            return EXIT_INSUFFICIENT
        write_baseline(baseline_path, current_all, identity, min_samples)
        print(
            json.dumps(
                summarize(
                    status="baseline-written",
                    identity=identity,
                    rows=len(current_all),
                    compared=0,
                    regressions=[],
                ),
                indent=2,
            )
        )
        return EXIT_OK

    baseline, meta, error = load_baseline(baseline_path)
    if error:
        reason = f"baseline {baseline_path} is {error}; refusing to pass"
        print(
            json.dumps(
                summarize(
                    status="invalid-baseline",
                    identity=identity,
                    rows=len(current_all),
                    compared=0,
                    regressions=[],
                    reason=reason,
                ),
                indent=2,
            )
        )
        return EXIT_INVALID

    mismatches = identity_mismatches(identity, meta)
    if mismatches and not args.allow_identity_change:
        print(
            json.dumps(
                summarize(
                    status="identity-mismatch",
                    identity=identity,
                    rows=len(current_all),
                    compared=0,
                    regressions=[],
                    reason="; ".join(mismatches),
                ),
                indent=2,
            )
        )
        return EXIT_INVALID
    if mismatches:
        print(
            "WARN: benchmark identity differs; comparing anyway: " + "; ".join(mismatches),
            file=sys.stderr,
        )

    current = {
        key: row
        for key, row in current_all.items()
        if int(row.get("samples_ok") or 0) >= min_samples
    }
    baseline_rows = {
        key: row for key, row in baseline.items() if int(row.get("samples_ok") or 0) >= min_samples
    }
    comparable = [key for key in current if key in baseline_rows]
    if not current:
        print(
            json.dumps(
                summarize(
                    status="insufficient-evidence",
                    identity=identity,
                    rows=0,
                    compared=0,
                    regressions=[],
                    reason=f"no current rows with >= {min_samples} samples",
                ),
                indent=2,
            )
        )
        return EXIT_INSUFFICIENT
    if not baseline_rows:
        print(
            json.dumps(
                summarize(
                    status="invalid-baseline",
                    identity=identity,
                    rows=len(current),
                    compared=0,
                    regressions=[],
                    reason=f"baseline has no rows with >= {min_samples} samples",
                ),
                indent=2,
            )
        )
        return EXIT_INVALID
    if not comparable:
        print(
            json.dumps(
                summarize(
                    status="insufficient-evidence",
                    identity=identity,
                    rows=len(current),
                    compared=0,
                    regressions=[],
                    reason="no baseline row matches the current model/skill/bucket keys",
                ),
                indent=2,
            )
        )
        return EXIT_INSUFFICIENT

    regressions = compare({key: current[key] for key in comparable}, baseline_rows)
    status = "regressions" if regressions else "pass"
    print(
        json.dumps(
            summarize(
                status=status,
                identity=identity,
                rows=len(current),
                compared=len(comparable),
                regressions=regressions,
            ),
            indent=2,
        )
    )
    if status == "pass":
        return EXIT_OK
    if args.fail_mode == "exit":
        return EXIT_REGRESSION
    if args.fail_mode == "warn":
        print("WARN: benchmark regressions detected", file=sys.stderr)
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
