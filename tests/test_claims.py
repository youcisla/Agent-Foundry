"""Tests for the claims registry, metrics generator, and claim checker (N20).

Offline and fast: no network, no provider, no daemon.
"""

import copy
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLAIMS = ROOT / "data" / "claims.json"


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(
        name.replace("-", "_"), ROOT / "scripts" / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


CHECK_CLAIMS = load_script("check-claims")
GEN_METRICS = load_script("gen-metrics")


def run_script(name: str, *args: str, timeout: int = 180) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("PYTHONPATH", str(ROOT))
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / f"{name}.py"), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        check=False,
    )


def fixture_page(text: str) -> Path:
    with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as handle:
        handle.write(f"<!doctype html><html><body><p>{text}</p></body></html>")
        name = handle.name
    return Path(name)


class ClaimsRegistryTests(unittest.TestCase):
    def setUp(self):
        self.registry = CHECK_CLAIMS.load_registry(CLAIMS)
        self.payload = CHECK_CLAIMS.read_metrics()

    def test_registry_is_valid(self):
        assert self.payload is not None
        values = CHECK_CLAIMS.metrics_map(self.payload)
        self.assertEqual(CHECK_CLAIMS.validate_registry(self.registry, values), [])

    def test_repository_claims_pass(self):
        result = CHECK_CLAIMS.check(self.registry, self.payload)
        self.assertEqual(result["failures"], [])
        self.assertGreater(len(result["replacements"]), 0)

    def test_readme_alone_passes(self):
        result = CHECK_CLAIMS.check(self.registry, self.payload, paths=["README.md"])
        self.assertEqual(result["failures"], [])

    def test_expired_verified_claim_fails(self):
        registry = copy.deepcopy(self.registry)
        for entry in registry["entries"]:
            if entry["id"] == "body-lines-max":
                entry["measured_at"] = "2020-01-01"
        values = CHECK_CLAIMS.metrics_map(self.payload)
        errors = CHECK_CLAIMS.validate_registry(registry, values)
        self.assertTrue(any("expired" in error for error in errors))

    def test_missing_producer_fails(self):
        registry = copy.deepcopy(self.registry)
        for entry in registry["entries"]:
            if entry["id"] == "body-kb-max":
                entry["producer"] = "cmd:python scripts/does-not-exist.py"
        values = CHECK_CLAIMS.metrics_map(self.payload)
        errors = CHECK_CLAIMS.validate_registry(registry, values)
        self.assertTrue(any("producer script missing" in error for error in errors))

    def test_unknown_metrics_key_fails(self):
        registry = copy.deepcopy(self.registry)
        for entry in registry["entries"]:
            if entry["id"] == "skills-total":
                entry["metrics_key"] = "not_a_metric"
        values = CHECK_CLAIMS.metrics_map(self.payload)
        errors = CHECK_CLAIMS.validate_registry(registry, values)
        self.assertTrue(any("metrics_key" in error for error in errors))


class ClaimsScanTests(unittest.TestCase):
    def setUp(self):
        self.registry = CHECK_CLAIMS.load_registry(CLAIMS)
        self.payload = CHECK_CLAIMS.read_metrics()

    def check_path(self, path: Path, text: str | None = None) -> list[str]:
        if text is not None:
            path.write_text(text, encoding="utf-8")
        try:
            result = CHECK_CLAIMS.check(self.registry, self.payload, paths=[str(path)])
        finally:
            path.unlink(missing_ok=True)
        return result["failures"]

    def test_unregistered_number_fails(self):
        page = fixture_page("")
        failures = self.check_path(
            page,
            "<!doctype html><html><body><p>Our runtime exposes 9 endpoints today.</p></body></html>",
        )
        self.assertTrue(
            any("unregistered number claim" in failure for failure in failures),
            failures,
        )

    def test_stale_generated_literal_fails(self):
        page = fixture_page("")
        failures = self.check_path(
            page, "<!doctype html><html><body><p>40 skills ship here.</p></body></html>"
        )
        self.assertTrue(any("does not match registry value" in f for f in failures), failures)

    def test_remove_claim_still_present_fails(self):
        page = fixture_page("")
        failures = self.check_path(
            page,
            "<!doctype html><html><body><p>Updated on every commit.</p></body></html>",
        )
        self.assertTrue(any("claim must be removed" in f for f in failures), failures)

    def test_data_metric_span_is_validated(self):
        page = fixture_page("")
        failures = self.check_path(
            page,
            '<!doctype html><html><body><span data-metric="skills">41</span></body></html>',
        )
        self.assertEqual(failures, [])

    def test_wrong_data_metric_span_fails(self):
        page = fixture_page("")
        failures = self.check_path(
            page,
            '<!doctype html><html><body><span data-metric="skills">40</span></body></html>',
        )
        self.assertTrue(
            any("metrics.js says" in f or "unregistered" in f for f in failures), failures
        )


class MetricsGeneratorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.payload = GEN_METRICS.collect_payload()

    def test_payload_contract(self):
        for key in GEN_METRICS.REQUIRED_KEYS:
            self.assertIn(key, self.payload)
        self.assertIsInstance(self.payload["gates"], list)
        self.assertTrue(self.payload["gates"])
        for gate in self.payload["gates"]:
            self.assertIn("name", gate)
            self.assertIn("scope", gate)
        self.assertEqual(self.payload["skills"], self.payload["core"] + self.payload["optional"])

    def test_counts_match_filesystem(self):
        core, optional = GEN_METRICS.skill_counts()
        self.assertEqual((self.payload["core"], self.payload["optional"]), (core, optional))
        self.assertEqual(self.payload["agents"], GEN_METRICS.agent_count())
        self.assertEqual(self.payload["adapters"], GEN_METRICS.adapter_counts()[0])

    def test_generation_is_deterministic(self):
        again = GEN_METRICS.collect_payload()
        self.assertEqual(
            GEN_METRICS.stable_payload(again),
            GEN_METRICS.stable_payload(self.payload),
        )

    def test_committed_outputs_are_current(self):
        self.assertEqual(GEN_METRICS.check_outputs(self.payload), [])

    def test_stale_payload_is_detected(self):
        stale = dict(self.payload)
        stale["commands"] = self.payload["commands"] + 1
        diffs = GEN_METRICS.stale_diffs(
            GEN_METRICS.stable_payload(stale), GEN_METRICS.read_metrics_js()
        )
        self.assertTrue(any("commands" in diff for diff in diffs), diffs)

    def test_metrics_js_is_consumed_by_pages(self):
        html_files = sorted((ROOT / "web").glob("*.html"))
        self.assertTrue(html_files)
        wired = [
            path.name for path in html_files if "metrics.js" in path.read_text(encoding="utf-8")
        ]
        self.assertEqual(wired, [path.name for path in html_files])

    def test_cli_check_passes(self):
        proc = run_script("gen-metrics", "--check")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("metrics check passed", proc.stdout)


class ClaimsCliTests(unittest.TestCase):
    def test_cli_check_passes(self):
        proc = run_script("check-claims")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("claim check passed", proc.stdout)

    def test_cli_reports_unregistered_fixture(self):
        page = fixture_page("")
        page.write_text(
            "<!doctype html><html><body><p>We run 7 endpoints here.</p></body></html>",
            encoding="utf-8",
        )
        try:
            proc = run_script("check-claims", "--paths", str(page))
        finally:
            page.unlink(missing_ok=True)
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("unregistered number claim", proc.stdout)
