#!/usr/bin/env python3
"""Generate per-skill evidence records and maturity tiers (N18).

A record is published evidence, not an assertion. It is regenerated from the
live corpus and the static content lint; the only human field is the review
stamp. Tiers:

  L0  Metadata          valid frontmatter (name, description, license, status, source)
  L1  Static contract   the content lint passes every check for the skill
  L2  Routing evidence  at least two labelled cases in the routing corpus with a
                        top-1 hit and documented neighbors/hard negatives
  L3  Behavioural       paired offline evaluation with at least three
                        deterministic-verifier tasks; stored artifact required
  L4  Field evidence    opt-in human feedback; recorded only when a reviewer
                        signs a record whose body hash is unchanged

Staleness is the anti-rot mechanism: a body edit changes the body hash, so the
record needs a regeneration and a new review before it can claim a tier again.

Usage:
  python scripts/gen-skill-evidence.py            # write data/skills/<id>.json
  python scripts/gen-skill-evidence.py --check    # fail on stale/inconsistent records
  python scripts/gen-skill-evidence.py --json     # machine-readable summary
  python scripts/gen-skill-evidence.py --write --reviewed-by "name"

Exit codes: 0 ok, 1 stale/inconsistent records, 2 usage or configuration error.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SKILLS_DIR = ROOT / "skills"
RECORDS_DIR = ROOT / "data" / "skills"
BASELINE = ROOT / "evals" / "routing" / "baseline.json"
EVALS_DIR = ROOT / "data" / "evals"
SCHEMA_VERSION = 1
TIER_NAMES = {
    0: "Metadata",
    1: "Static contract",
    2: "Routing evidence",
    3: "Behavioural evidence",
    4: "Field evidence",
}


def load_script(file_name: str, module_name: str):
    spec = importlib.util.spec_from_file_location(module_name, ROOT / "scripts" / file_name)
    if spec is None or spec.loader is None:
        raise SystemExit(f"error: cannot load scripts/{file_name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def git_revision() -> str:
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


def body_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def discover_skills() -> list[Path]:
    skills_root = SKILLS_DIR
    return sorted(
        path
        for path in skills_root.glob("**/SKILL.md")
        if path.is_file() and path.parent.parent.parent == skills_root
    )


def load_behavioural(evals_dir: Path) -> dict[str, dict]:
    """Collect paired-eval artefacts. Schema is documented in docs/testing.md."""
    evidence: dict[str, dict] = {}
    if not evals_dir.is_dir():
        return evidence
    for path in sorted(evals_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        results = data.get("results") if isinstance(data, dict) else data
        if not isinstance(results, list):
            continue
        for entry in results:
            if not isinstance(entry, dict):
                continue
            skill = entry.get("skill") or entry.get("skill_id")
            tasks = entry.get("tasks")
            if not isinstance(skill, str) or not isinstance(tasks, list):
                continue
            deterministic = [
                task
                for task in tasks
                if isinstance(task, dict)
                and str(task.get("verifier", "")).lower() == "deterministic"
            ]
            passed = [task for task in deterministic if task.get("passed") is True]
            if len(deterministic) < 3:
                continue
            evidence[skill] = {
                "status": "recorded",
                "tasks": len(deterministic),
                "passed": len(passed),
                "artifact": path.relative_to(ROOT).as_posix(),
                "run_id": str(data.get("run_id", path.stem))
                if isinstance(data, dict)
                else path.stem,
                "revision": str(data.get("revision", "unknown"))
                if isinstance(data, dict)
                else "unknown",
                "provider_stub": bool(data.get("provider_stub", False))
                if isinstance(data, dict)
                else False,
            }
    return evidence


def routing_evidence(route_module, skills_dir: Path) -> dict:
    """Run the offline routing evaluation once and index it by skill."""
    cases = route_module.load_prompts(route_module.DEFAULT_PROMPTS)
    index = route_module.build_index(skills_dir)
    errors, stats = route_module.validate_corpus(cases, index)
    if errors:
        raise SystemExit("error: routing corpus invalid; fix it before generating records")
    cfg = route_module.PlannerConfig(semantic_enabled=False, rerank_enabled=False)
    result = route_module.evaluate(cases, index, cfg)
    digest = route_module.corpus_digest(route_module.DEFAULT_PROMPTS)
    neighbours: dict[str, set[str]] = {}
    for case in cases:
        expected = case["expected_skill"]
        bucket = neighbours.setdefault(expected, set())
        for alternate in case["acceptable_top3"]:
            if alternate != expected:
                bucket.add(alternate)
        bucket.update(case["hard_negatives"])
    hard_negatives: dict[str, set[str]] = {}
    for case in cases:
        hard_negatives.setdefault(case["expected_skill"], set()).update(case["hard_negatives"])
    for skill_id, row in result["per_skill"].items():
        rows = [entry for entry in result["failures"] if entry["expected"] == skill_id]
        row["failures"] = [entry["id"] for entry in rows]
    return {
        "corpus_sha256": digest,
        "corpus_path": route_module.DEFAULT_PROMPTS.relative_to(ROOT).as_posix(),
        "cases": stats["cases"],
        "splits": stats["splits"],
        "per_skill": result["per_skill"],
        "neighbours": {key: sorted(value) for key, value in neighbours.items()},
        "hard_negatives": {key: sorted(value) for key, value in hard_negatives.items()},
        "metrics": result["metrics"],
    }


def _run_check(check, entry) -> list[str]:
    try:
        return list(check(entry))
    except Exception as exc:  # a broken check must be visible, not fatal
        return [f"lint check unavailable: {exc}"]


def static_evidence(lint_module, path: Path) -> dict:
    entry = lint_module.catalog.load_skill(path, repo_root=ROOT)
    metadata_errors = _run_check(lint_module.check_metadata, entry)
    failed_checks: list[str] = []
    errors: list[str] = []
    for name, check in lint_module.SKILL_CHECKS.items():
        check_errors = _run_check(check, entry)
        if check_errors:
            failed_checks.append(name)
            errors.extend(f"{name}: {error}" for error in check_errors)
    return {
        "metadata_valid": not metadata_errors,
        "metadata_errors": metadata_errors,
        "lint_pass": not errors,
        "lint_errors": errors,
        "failed_checks": failed_checks,
        "checks_run": sorted(lint_module.SKILL_CHECKS),
    }


def compute_tier(static: dict, routing: dict | None, behavioural: dict | None) -> int:
    if not static["metadata_valid"]:
        return 0
    if not static["lint_pass"]:
        return 1
    tier = 1
    if routing is not None and routing["cases"] >= 2 and routing["top1"] >= 1:
        tier = 2
    if (
        tier >= 2
        and behavioural is not None
        and behavioural["tasks"] >= 3
        and behavioural.get("artifact")
        and (ROOT / behavioural["artifact"]).is_file()
    ):
        tier = 3
    return tier


def build_record(
    skill: dict,
    path: Path,
    static: dict,
    routing: dict | None,
    behavioural: dict | None,
    previous: dict | None,
    corpus_sha: str,
    neighbours: list[str],
    hard_negatives: list[str],
) -> dict:
    current_hash = body_sha256(path)
    tier = compute_tier(static, routing, behavioural)
    reviewer = ""
    last_verified = {"revision": "", "date": "", "reviewer": ""}
    needs_review = False
    if previous is not None:
        same_body = previous.get("body_sha256") == current_hash
        if same_body:
            reviewer = str(previous.get("last_verified", {}).get("reviewer", ""))
            last_verified = dict(previous.get("last_verified", last_verified))
            if previous.get("tier") == 4 and reviewer:
                # A human-signed field tier survives only an unchanged body.
                tier = 4
        else:
            # Machine-derived tiers (L0-L3) are regenerated from the new
            # evidence; a human sign-off is invalidated and must be re-stamped.
            needs_review = bool(previous.get("reviewer"))
    caveats: list[str] = [
        "Routing evidence proves skill selection only; it is not task efficacy.",
        "L4 field evidence is never auto-assigned; it requires a human reviewer.",
    ]
    routing_record = {
        "corpus_sha256": corpus_sha,
        "corpus_path": "evals/routing/prompts.jsonl",
        "cases": 0,
        "top1": 0,
        "top3": 0,
        "top1_rate": 0.0,
        "top3_rate": 0.0,
        "neighbours": [],
        "hard_negatives": [],
        "flagged_for_review": False,
        "note": "no labelled case in the corpus",
    }
    if routing is not None:
        cases = int(routing["cases"])
        rate = round(int(routing["top1"]) / cases, 6) if cases else 0.0
        routing_record = {
            "corpus_sha256": corpus_sha,
            "corpus_path": "evals/routing/prompts.jsonl",
            "cases": cases,
            "top1": int(routing["top1"]),
            "top3": int(routing["top3"]),
            "top1_rate": rate,
            "top3_rate": round(int(routing["top3"]) / cases, 6) if cases else 0.0,
            "neighbours": neighbours[:6],
            "hard_negatives": hard_negatives[:6],
            "flagged_for_review": rate < 0.5,
            "note": "top-1 below half of own cases; description or trigger needs work"
            if rate < 0.5
            else "top-1 evidence present",
        }
    if behavioural is not None:
        behavioural_record = dict(behavioural)
    else:
        behavioural_record = {
            "status": "insufficient",
            "tasks": 0,
            "passed": 0,
            "artifact": None,
            "run_id": None,
            "revision": None,
            "provider_stub": False,
        }
    record = {
        "schema_version": SCHEMA_VERSION,
        "skill": skill["id"],
        "category": skill["category"],
        "path": path.relative_to(ROOT).as_posix(),
        "body_sha256": current_hash,
        "tier": tier,
        "tier_name": TIER_NAMES[tier],
        "max_auto_tier": 3,
        "evidence": {
            "metadata": {
                "valid": static["metadata_valid"],
                "errors": static["metadata_errors"],
            },
            "static": {
                "lint_pass": static["lint_pass"],
                "failed_checks": static["failed_checks"],
                "errors": static["lint_errors"],
            },
            "routing": routing_record,
            "behavioural": behavioural_record,
            "field": {"status": "none", "sample": 0},
        },
        "last_verified": last_verified,
        "reviewer": reviewer,
        "needs_review": needs_review,
        "exceptions": [],
        "caveats": caveats,
    }
    return record


def compute_records(
    *,
    skills_dir: Path,
    baseline: Path,
    evals_dir: Path,
    output_dir: Path,
) -> tuple[list[dict], dict]:
    route = load_script("foundry-route-eval.py", "foundry_route_eval")
    lint = load_script("foundry-lint.py", "foundry_lint")
    if not baseline.is_file():
        raise SystemExit(f"error: routing baseline missing: {baseline}")
    routing = routing_evidence(route, skills_dir)
    behavioural = load_behavioural(evals_dir)
    index = route.build_index(skills_dir)
    skills = route.skill_ids(index)
    paths = discover_skills()
    previous: dict[str, dict] = {}
    for path in sorted(output_dir.glob("*.json")) if output_dir.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict) and isinstance(data.get("skill"), str):
            previous[data["skill"]] = data
    records: list[dict] = []
    for path in paths:
        skill_id = path.parent.name
        if not route.ID_RE.match(skill_id):
            skill_id = skill_id.lower()
        if skill_id not in skills:
            continue
        skill = {"id": skill_id, "category": skills[skill_id]["category"]}
        static = static_evidence(lint, path)
        records.append(
            build_record(
                skill,
                path,
                static,
                routing["per_skill"].get(skill_id),
                behavioural.get(skill_id),
                previous.get(skill_id),
                routing["corpus_sha256"],
                routing["neighbours"].get(skill_id, []),
                routing["hard_negatives"].get(skill_id, []),
            )
        )
    summary = {
        "records": len(records),
        "tiers": {str(tier): sum(1 for row in records if row["tier"] == tier) for tier in range(5)},
        "core_l2": sum(1 for row in records if row["category"] == "core" and row["tier"] >= 2),
        "core_total": sum(1 for row in records if row["category"] == "core"),
        "l3": sorted(row["skill"] for row in records if row["tier"] == 3),
        "l4": sorted(row["skill"] for row in records if row["tier"] == 4),
        "needs_review": sorted(row["skill"] for row in records if row["needs_review"]),
        "flagged": sorted(
            row["skill"] for row in records if row["evidence"]["routing"].get("flagged_for_review")
        ),
        "corpus_sha256": routing["corpus_sha256"],
        "routing_metrics": routing["metrics"]["all"],
        "revision": git_revision(),
    }
    return records, summary


def write_records(records: list[dict], output_dir: Path, reviewed_by: str) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    revision = git_revision()
    expected_names = set()
    for record in records:
        if reviewed_by:
            record["reviewer"] = reviewed_by
            record["last_verified"] = {
                "revision": revision,
                "date": today,
                "reviewer": reviewed_by,
            }
            record["needs_review"] = False
        name = f"{record['skill']}.json"
        expected_names.add(name)
        (output_dir / name).write_text(
            json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    for stale in output_dir.glob("*.json"):
        if stale.name not in expected_names:
            stale.unlink()


def check_records(records: list[dict], output_dir: Path) -> list[str]:
    failures: list[str] = []
    if not output_dir.is_dir():
        return [f"record directory missing: {output_dir.relative_to(ROOT)}"]
    disk: dict[str, dict] = {}
    for path in sorted(output_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            failures.append(f"{path.name}: unreadable record ({exc})")
            continue
        skill = data.get("skill") if isinstance(data, dict) else None
        if not isinstance(skill, str):
            failures.append(f"{path.name}: record has no skill id")
            continue
        disk[skill] = data
    expected = {record["skill"]: record for record in records}
    for skill_id in sorted(expected):
        want = expected[skill_id]
        road = disk.get(skill_id)
        if road is None:
            failures.append(f"{skill_id}: record missing; run python scripts/gen-skill-evidence.py")
            continue
        if road.get("body_sha256") != want["body_sha256"]:
            failures.append(
                f"{skill_id}: body changed since the record was reviewed; run "
                "gen-skill-evidence.py --write then re-review (--reviewed-by NAME)"
            )
            continue
        if road.get("tier") != want["tier"]:
            failures.append(
                f"{skill_id}: tier {road.get('tier')} != regenerated tier "
                f"{want['tier']}; run gen-skill-evidence.py"
            )
        if (
            road.get("evidence", {}).get("routing", {}).get("corpus_sha256")
            != want["evidence"]["routing"]["corpus_sha256"]
        ):
            failures.append(f"{skill_id}: routing corpus changed; regenerate the record")
        if want.get("needs_review") and not road.get("needs_review"):
            failures.append(f"{skill_id}: record needs review but is marked reviewed")
        if road.get("needs_review"):
            failures.append(f"{skill_id}: record is marked needs_review; review and re-stamp")
    for skill_id in sorted(set(disk) - set(expected)):
        failures.append(f"{skill_id}: record exists for a skill that no longer exists")
    return failures


def print_summary(summary: dict, solved: list[str] | None = None) -> None:
    tiers = summary["tiers"]
    print(
        f"skill evidence: {summary['records']} records "
        f"(L0 {tiers.get('0', 0)}, L1 {tiers.get('1', 0)}, L2 {tiers.get('2', 0)}, "
        f"L3 {tiers.get('3', 0)}, L4 {tiers.get('4', 0)})"
    )
    print(
        f"core at L2+: {summary['core_l2']}/{summary['core_total']}  "
        f"L3 cohort: {len(summary['l3'])} (target 5)"
    )
    metrics = summary["routing_metrics"]
    print(
        f"routing corpus: top-1 {metrics['top1_rate']:.1%}, top-3 {metrics['top3_rate']:.1%}; "
        f"sha256 {summary['corpus_sha256'][:12]}"
    )
    if summary["flagged"]:
        print(
            "flagged for content work (below half of own cases): " + ", ".join(summary["flagged"])
        )
    if summary["needs_review"]:
        print("needs review: " + ", ".join(summary["needs_review"]))
    if solved:
        print("stale/inconsistent records:")
        for item in solved:
            print(f"  - {item}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate skill evidence records.")
    parser.add_argument("--check", action="store_true", help="fail on stale records")
    parser.add_argument("--write", action="store_true", help="write records (default)")
    parser.add_argument("--json", action="store_true", help="machine-readable summary")
    parser.add_argument("--output-dir", type=Path, default=RECORDS_DIR)
    parser.add_argument("--skills", type=Path, default=SKILLS_DIR)
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    parser.add_argument("--evals-dir", type=Path, default=EVALS_DIR)
    parser.add_argument(
        "--reviewed-by",
        default="",
        help="human reviewer name; stamps last_verified and clears needs_review",
    )
    args = parser.parse_args(argv)

    records, summary = compute_records(
        skills_dir=args.skills,
        baseline=args.baseline,
        evals_dir=args.evals_dir,
        output_dir=args.output_dir,
    )
    problems: list[str] = []
    if args.check:
        problems = check_records(records, args.output_dir)
        summary["ok"] = not problems
        summary["problems"] = problems
    else:
        write_records(records, args.output_dir, args.reviewed_by)
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print_summary(summary, problems)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
