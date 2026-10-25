"""N14: benchmark evidence rules and the JSON performance harness."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BENCH_SCRIPT = ROOT / "scripts" / "foundry-bench.py"
PERF_SCRIPT = ROOT / "scripts" / "bench.py"


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, *args],
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
        timeout=120,
    )


def _seed(db: Path, duration_ms: float, samples: int = 3) -> None:
    from agent_foundry.logging_db import init_db
    from agent_foundry.perf_cache import record_sample

    init_db(db)
    for _ in range(samples):
        record_sample(
            db,
            model="m",
            skill_id="s",
            queue_depth=1,
            duration_ms=duration_ms,
            success=True,
        )


class FoundryBenchEvidenceTests(unittest.TestCase):
    def test_missing_baseline_refuses_to_pass(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            _seed(db, 100)
            result = _run(
                str(BENCH_SCRIPT), "--db", str(db), "--baseline", str(Path(d) / "no.json")
            )
        self.assertEqual(result.returncode, 2)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "invalid-baseline")
        self.assertIn("missing", report["reason"])

    def test_malformed_baseline_refuses_to_pass(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            _seed(db, 100)
            baseline = Path(d) / "baseline.json"
            baseline.write_text("{not json", encoding="utf-8")
            result = _run(str(BENCH_SCRIPT), "--db", str(db), "--baseline", str(baseline))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout)["status"], "invalid-baseline")

    def test_no_current_samples_is_insufficient_evidence(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            _seed(db, 100)
            baseline = Path(d) / "baseline.json"
            refresh = _run(
                str(BENCH_SCRIPT),
                "--db",
                str(db),
                "--baseline",
                str(baseline),
                "--refresh-baseline",
            )
            self.assertEqual(refresh.returncode, 0, refresh.stderr)
            empty_db = Path(d) / "empty.db"
            from agent_foundry.logging_db import init_db

            init_db(empty_db)
            result = _run(str(BENCH_SCRIPT), "--db", str(empty_db), "--baseline", str(baseline))
        self.assertEqual(result.returncode, 3)
        self.assertEqual(json.loads(result.stdout)["status"], "insufficient-evidence")

    def test_baseline_records_identity_and_samples(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            _seed(db, 100)
            baseline = Path(d) / "baseline.json"
            result = _run(
                str(BENCH_SCRIPT),
                "--db",
                str(db),
                "--baseline",
                str(baseline),
                "--refresh-baseline",
                "--environment",
                "ci-linux",
                "--revision",
                "abc123",
                "--cohort",
                "routing",
                "--min-samples",
                "2",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(baseline.read_text())
        meta = data["_meta"]
        self.assertEqual(meta["format"], 2)
        self.assertEqual(meta["environment"], "ci-linux")
        self.assertEqual(meta["revision"], "abc123")
        self.assertEqual(meta["cohort"], "routing")
        self.assertEqual(meta["min_samples"], 2)
        self.assertIn("m|s|1", data)

    def test_identity_mismatch_refuses_comparison(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            _seed(db, 100)
            baseline = Path(d) / "baseline.json"
            _run(
                str(BENCH_SCRIPT),
                "--db",
                str(db),
                "--baseline",
                str(baseline),
                "--refresh-baseline",
                "--environment",
                "machine-a",
            )
            result = _run(
                str(BENCH_SCRIPT),
                "--db",
                str(db),
                "--baseline",
                str(baseline),
                "--environment",
                "machine-b",
            )
        self.assertEqual(result.returncode, 2)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "identity-mismatch")
        self.assertIn("environment", report["reason"])

    def test_regression_is_detected_and_clean_run_passes(self):
        with tempfile.TemporaryDirectory() as d:
            baseline_db = Path(d) / "baseline.db"
            _seed(baseline_db, 100)
            baseline = Path(d) / "baseline.json"
            refresh = _run(
                str(BENCH_SCRIPT),
                "--db",
                str(baseline_db),
                "--baseline",
                str(baseline),
                "--refresh-baseline",
            )
            self.assertEqual(refresh.returncode, 0, refresh.stderr)
            clean = _run(str(BENCH_SCRIPT), "--db", str(baseline_db), "--baseline", str(baseline))
            self.assertEqual(clean.returncode, 0, clean.stdout)
            self.assertEqual(json.loads(clean.stdout)["status"], "pass")

            slow_db = Path(d) / "slow.db"
            _seed(slow_db, 400)
            slow = _run(str(BENCH_SCRIPT), "--db", str(slow_db), "--baseline", str(baseline))
        self.assertEqual(slow.returncode, 1)
        report = json.loads(slow.stdout)
        self.assertEqual(report["status"], "regressions")
        self.assertEqual(report["regressions"][0]["key"], "m|s|1")

    def test_too_few_samples_is_insufficient(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "log.db"
            _seed(db, 100, samples=1)
            baseline = Path(d) / "baseline.json"
            refresh = _run(
                str(BENCH_SCRIPT),
                "--db",
                str(db),
                "--baseline",
                str(baseline),
                "--refresh-baseline",
                "--min-samples",
                "1",
            )
            self.assertEqual(refresh.returncode, 0, refresh.stderr)
            result = _run(str(BENCH_SCRIPT), "--db", str(db), "--baseline", str(baseline))
        # Default minimum is 3 samples; a single sample cannot gate anything.
        self.assertEqual(result.returncode, 3)
        self.assertEqual(json.loads(result.stdout)["status"], "insufficient-evidence")


class BenchHarnessTests(unittest.TestCase):
    def test_json_report_has_all_metrics(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "bench.json"
            result = _run(
                str(PERF_SCRIPT),
                "--iterations",
                "1",
                "--db-rows",
                "10",
                "--json",
                "--out",
                str(out),
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(out.read_text())
        self.assertEqual(report["report_version"], 1)
        self.assertIn("environment", report)
        for metric in ("cli_help", "plan", "index_build", "mcp_roundtrip", "db_growth"):
            self.assertIn(metric, report["metrics"], metric)
        self.assertIn("p50_ms", report["metrics"]["plan"])
        self.assertIn("p95_ms", report["metrics"]["plan"])
        self.assertGreater(report["metrics"]["cli_help"]["cold_ms"], 0)

    def test_baseline_comparison_on_identical_environment(self):
        with tempfile.TemporaryDirectory() as d:
            baseline = Path(d) / "baseline.json"
            first = _run(
                str(PERF_SCRIPT), "--iterations", "1", "--db-rows", "5", "--out", str(baseline)
            )
            self.assertEqual(first.returncode, 0, first.stderr)
            second = _run(
                str(PERF_SCRIPT),
                "--iterations",
                "1",
                "--db-rows",
                "5",
                "--baseline",
                str(baseline),
            )
        self.assertEqual(second.returncode, 0, second.stderr)
        report = json.loads(second.stdout)
        self.assertEqual(report["baseline"]["status"], "pass")


if __name__ == "__main__":
    unittest.main()
