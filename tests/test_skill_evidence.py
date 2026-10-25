"""Tests for skill evidence records and maturity tiers (N18).

Offline: regenerates the records from the live corpus and lint, and verifies the
committed sidecars agree. No provider call, no network.
"""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar

ROOT = Path(__file__).resolve().parent.parent
RECORDS = ROOT / "data" / "skills"


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(
        name.replace("-", "_"), ROOT / "scripts" / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


EVIDENCE = load_script("gen-skill-evidence")

_CACHE: dict = {}


def get_records():
    if "records" not in _CACHE:
        _CACHE["records"], _CACHE["summary"] = EVIDENCE.compute_records(
            skills_dir=ROOT / "skills",
            baseline=ROOT / "evals" / "routing" / "baseline.json",
            evals_dir=ROOT / "data" / "evals",
            output_dir=RECORDS,
        )
    return _CACHE["records"], _CACHE["summary"]


class SkillEvidenceRecordTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.records, cls.summary = get_records()

    def test_one_record_per_skill(self):
        self.assertEqual(len(self.records), 41)
        disk = sorted(path.stem for path in RECORDS.glob("*.json"))
        self.assertEqual(sorted(record["skill"] for record in self.records), disk)

    def test_committed_records_are_current(self):
        self.assertEqual(EVIDENCE.check_records(self.records, RECORDS), [])

    def test_records_are_deterministic(self):
        again, _ = EVIDENCE.compute_records(
            skills_dir=ROOT / "skills",
            baseline=ROOT / "evals" / "routing" / "baseline.json",
            evals_dir=ROOT / "data" / "evals",
            output_dir=RECORDS,
        )
        self.assertEqual(
            json.dumps(self.records, sort_keys=True),
            json.dumps(again, sort_keys=True),
        )

    def test_every_record_has_body_hash(self):
        for record in self.records:
            path = ROOT / record["path"]
            self.assertEqual(record["body_sha256"], EVIDENCE.body_sha256(path))

    def test_all_core_skills_have_routing_evidence(self):
        core = [row for row in self.records if row["category"] == "core"]
        self.assertEqual(len(core), 31)
        for record in core:
            routing = record["evidence"]["routing"]
            self.assertGreaterEqual(routing["cases"], 2, record["skill"])
            self.assertGreaterEqual(routing["top1"], 1, record["skill"])
            # L2 also requires L1 (static lint). If the content lint currently
            # fails for a body that is being upgraded, the tier correctly drops
            # to L1; it must recover as soon as the lint passes.
            if record["evidence"]["static"]["lint_pass"]:
                self.assertGreaterEqual(record["tier"], 2, record["skill"])

    def test_summary_reports_the_l3_gap(self):
        self.assertEqual(self.summary["l3"], [])
        linted_core = [
            row
            for row in self.records
            if row["category"] == "core" and row["evidence"]["static"]["lint_pass"]
        ]
        self.assertEqual(self.summary["core_l2"], len(linted_core))
        for record in self.records:
            self.assertEqual(record["evidence"]["behavioural"]["status"], "insufficient")

    def test_no_record_claims_field_evidence(self):
        for record in self.records:
            self.assertNotEqual(record["tier"], 4)
            self.assertEqual(record["evidence"]["field"]["status"], "none")


class SocketEvidenceCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.records, _ = get_records()

    def temp_records(self) -> Path:
        handle = tempfile.TemporaryDirectory()
        self.addCleanup(handle.cleanup)
        out = Path(handle.name) / "skills"
        EVIDENCE.write_records(self.records, out, "")
        return out

    def test_detects_body_hash_change(self):
        out = self.temp_records()
        path = out / "anti-slop.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["body_sha256"] = "0" * 64
        path.write_text(json.dumps(data), encoding="utf-8")
        failures = EVIDENCE.check_records(self.records, out)
        self.assertTrue(any("body changed" in failure for failure in failures), failures)

    def test_detects_tier_mismatch(self):
        out = self.temp_records()
        path = out / "anti-slop.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["tier"] = 1
        path.write_text(json.dumps(data), encoding="utf-8")
        failures = EVIDENCE.check_records(self.records, out)
        self.assertTrue(any("tier" in failure for failure in failures), failures)

    def test_detects_missing_record(self):
        out = self.temp_records()
        (out / "anti-slop.json").unlink()
        failures = EVIDENCE.check_records(self.records, out)
        self.assertTrue(any("record missing" in failure for failure in failures), failures)

    def test_detects_stale_corpus_hash(self):
        out = self.temp_records()
        path = out / "anti-slop.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["evidence"]["routing"]["corpus_sha256"] = "1" * 64
        path.write_text(json.dumps(data), encoding="utf-8")
        failures = EVIDENCE.check_records(self.records, out)
        self.assertTrue(any("corpus changed" in failure for failure in failures), failures)


class TierRuleTests(unittest.TestCase):
    static_pass: ClassVar[dict] = {
        "metadata_valid": True,
        "metadata_errors": [],
        "lint_pass": True,
        "lint_errors": [],
        "failed_checks": [],
        "checks_run": [],
    }
    routing_ok: ClassVar[dict] = {
        "cases": 2,
        "top1": 2,
        "top3": 2,
        "top1_rate": 1.0,
        "top3_rate": 1.0,
    }

    def test_metadata_failure_is_l0(self):
        static = dict(self.static_pass, metadata_valid=False)
        self.assertEqual(EVIDENCE.compute_tier(static, None, None), 0)

    def test_lint_failure_is_l1(self):
        static = dict(self.static_pass, lint_pass=False)
        self.assertEqual(EVIDENCE.compute_tier(static, self.routing_ok, None), 1)

    def test_routing_evidence_is_l2(self):
        self.assertEqual(EVIDENCE.compute_tier(self.static_pass, self.routing_ok, None), 2)

    def test_single_case_does_not_reach_l2(self):
        routing = {"cases": 1, "top1": 1, "top3": 1}
        self.assertEqual(EVIDENCE.compute_tier(self.static_pass, routing, None), 1)

    def test_behavioural_evidence_is_l3(self):
        behavioural = {"tasks": 3, "passed": 3, "artifact": "README.md"}
        self.assertEqual(EVIDENCE.compute_tier(self.static_pass, self.routing_ok, behavioural), 3)

    def test_behavioural_evidence_needs_artifact(self):
        behavioural = {"tasks": 3, "passed": 3, "artifact": "does/not/exist.json"}
        self.assertEqual(EVIDENCE.compute_tier(self.static_pass, self.routing_ok, behavioural), 2)

    def test_behavioural_loader_requires_three_deterministic_tasks(self):
        fixture = ROOT / ".tmp" / "evidence-test"
        fixture.mkdir(parents=True, exist_ok=True)
        run = fixture / "run-1.json"
        payload = {
            "run_id": "run-1",
            "revision": "abc1234",
            "provider_stub": True,
            "results": [
                {
                    "skill": "anti-slop",
                    "tasks": [
                        {"id": "t1", "verifier": "deterministic", "passed": True},
                        {"id": "t2", "verifier": "deterministic", "passed": False},
                        {"id": "t3", "verifier": "deterministic", "passed": True},
                    ],
                },
                {
                    "skill": "verify-first",
                    "tasks": [
                        {"id": "t1", "verifier": "deterministic", "passed": True},
                        {"id": "t2", "verifier": "judge", "passed": True},
                    ],
                },
            ],
        }
        run.write_text(json.dumps(payload), encoding="utf-8")
        try:
            evidence = EVIDENCE.load_behavioural(fixture)
        finally:
            run.unlink(missing_ok=True)
            fixture.rmdir()
        self.assertIn("anti-slop", evidence)
        self.assertNotIn("verify-first", evidence)
        self.assertEqual(evidence["anti-slop"]["tasks"], 3)
        self.assertEqual(evidence["anti-slop"]["artifact"], ".tmp/evidence-test/run-1.json")
