#!/usr/bin/env python3
"""Offline routing evaluation for the Agent Foundry skill corpus.

Builds the real skill index from disk and ranks it with ``planner.rank_skills``
on the pure lexical path: no provider call, no semantic model, no graph file,
and no LLM rerank. It reports top-1, top-3 (acceptable top-3), strict top-3 and
MRR, prints every per-skill top-1 miss and the most common confusions, and can
gate a committed baseline for regressions.

Modes:
  (default)          human-readable report, exit 0
  --check            regression gate against evals/routing/baseline.json
  --update-baseline  rewrite the committed baseline after a reviewed change
  --json             machine-readable result on stdout (combines with --check)
  --self-test        offline checks: corpus schema, determinism, gate logic

Exit codes: 0 ok, 1 gate/corpus failure, 2 usage or configuration error.

Routing evidence proves *selection*, not task outcome. It is not an efficacy
claim and must never be presented as one.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_foundry.config import PlannerConfig
from agent_foundry.indexer import build_index
from agent_foundry.models import SkillIndex
from agent_foundry.planner import rank_skills

DEFAULT_PROMPTS = REPO_ROOT / "evals" / "routing" / "prompts.jsonl"
DEFAULT_BASELINE = REPO_ROOT / "evals" / "routing" / "baseline.json"
DEFAULT_THRESHOLDS = REPO_ROOT / "evals" / "routing" / "thresholds.json"
DEFAULT_SKILLS = REPO_ROOT / "skills"

SCHEMA_VERSION = 1
SPLITS = ("all", "dev", "holdout")
REQUIRED_FIELDS = (
    "id",
    "prompt",
    "expected_skill",
    "acceptable_top3",
    "hard_negatives",
    "split",
)
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
MIN_CASES = 100
MIN_HOLDOUT_FRACTION = 0.20
MAX_HOLDOUT_FRACTION = 0.35
MRR_DIGITS = 6


def _round(value: float) -> float:
    return round(float(value), MRR_DIGITS)


def load_prompts(path: Path) -> list[dict]:
    """Read and parse the JSONL corpus. Raises SystemExit(2) on syntax errors."""
    if not path.is_file():
        print(f"error: prompt corpus not found: {path}", file=sys.stderr)
        raise SystemExit(2)
    cases: list[dict] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            print(f"error: {path.name}:{lineno}: invalid JSON: {exc}", file=sys.stderr)
            raise SystemExit(2) from exc
        if not isinstance(item, dict):
            print(f"error: {path.name}:{lineno}: row is not an object", file=sys.stderr)
            raise SystemExit(2)
        cases.append(item)
    return cases


def corpus_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def skill_ids(index: SkillIndex) -> dict[str, dict]:
    """Map skill id -> {category, license} for real skills."""
    out: dict[str, dict] = {}
    for skill in index.skills:
        if skill.is_fallback:
            continue
        out[skill.id] = {"category": skill.category, "license": skill.license}
    return out


def validate_corpus(
    cases: list[dict],
    index: SkillIndex,
    *,
    source: str = "prompts.jsonl",
) -> tuple[list[str], dict]:
    """Validate the corpus contract against the live index. Returns errors and stats."""
    errors: list[str] = []
    skills = skill_ids(index)
    core = sorted(sid for sid, meta in skills.items() if meta["category"] == "core")
    optional = sorted(sid for sid, meta in skills.items() if meta["category"] == "optional")
    seen_ids: set[str] = set()
    seen_prompts: set[str] = set()
    split_counts: Counter = Counter()
    expected_counts: Counter = Counter()

    for position, case in enumerate(cases, 1):
        where = f"{source}:row {position}"
        missing = [field for field in REQUIRED_FIELDS if field not in case]
        if missing:
            errors.append(f"{where}: missing fields: {', '.join(missing)}")
            continue
        case_id = case["id"]
        if not isinstance(case_id, str) or not ID_RE.match(case_id):
            errors.append(f"{where}: invalid id {case_id!r} (lowercase kebab-case)")
            continue
        if case_id in seen_ids:
            errors.append(f"{where}: duplicate id {case_id!r}")
        seen_ids.add(case_id)
        where = f"{source}:{case_id}"

        prompt = case["prompt"]
        if not isinstance(prompt, str) or not 15 <= len(prompt.strip()) <= 500:
            errors.append(f"{where}: prompt must be a string of 15-500 characters")
            continue
        normalized = " ".join(prompt.lower().split())
        if normalized in seen_prompts:
            errors.append(f"{where}: duplicate prompt text")
        seen_prompts.add(normalized)

        expected = case["expected_skill"]
        if not isinstance(expected, str) or expected not in skills:
            errors.append(f"{where}: expected_skill {expected!r} is not a real skill")
            continue
        accepted = case["acceptable_top3"]
        if not isinstance(accepted, list) or not accepted:
            errors.append(f"{where}: acceptable_top3 must be a non-empty list")
            continue
        bad = [sid for sid in accepted if not isinstance(sid, str) or sid not in skills]
        if bad:
            errors.append(f"{where}: acceptable_top3 has unknown ids {bad}")
        if expected not in accepted:
            errors.append(f"{where}: acceptable_top3 must include expected_skill")
        negatives = case["hard_negatives"]
        if not isinstance(negatives, list):
            errors.append(f"{where}: hard_negatives must be a list")
        else:
            bad_neg = [sid for sid in negatives if not isinstance(sid, str) or sid not in skills]
            if bad_neg:
                errors.append(f"{where}: hard_negatives has unknown ids {bad_neg}")
            # A hard negative may also be an acceptable top-3 alternative: it is
            # the "tempting but wrong for top-1" pick that disambiguation tests.
            if expected in negatives:
                errors.append(f"{where}: hard_negatives must not include expected_skill")

        split = case["split"]
        if split not in ("dev", "holdout"):
            errors.append(f"{where}: split must be 'dev' or 'holdout', got {split!r}")
        else:
            split_counts[split] += 1
        expected_counts[expected] += 1
        if not isinstance(case.get("notes"), str) or not case.get("notes", "").strip():
            errors.append(f"{where}: notes must be a non-empty string")

    total = len(cases)
    if total < MIN_CASES:
        errors.append(f"{source}: {total} cases; at least {MIN_CASES} are required")
    covered = set(expected_counts)
    uncovered = sorted(set(skills) - covered)
    if uncovered:
        errors.append(f"{source}: no labelled case covers: {', '.join(uncovered)}")
    for skill_id in core:
        if expected_counts[skill_id] < 2:
            errors.append(
                f"{source}: core skill {skill_id!r} has {expected_counts[skill_id]} "
                "case(s); at least 2 are required"
            )
    holdout = split_counts.get("holdout", 0)
    fraction = holdout / total if total else 0.0
    if total and not MIN_HOLDOUT_FRACTION <= fraction <= MAX_HOLDOUT_FRACTION:
        errors.append(
            f"{source}: holdout fraction {fraction:.3f} outside "
            f"[{MIN_HOLDOUT_FRACTION}, {MAX_HOLDOUT_FRACTION}]"
        )

    stats = {
        "path": source,
        "sha256": "",
        "cases": total,
        "splits": {split: split_counts.get(split, 0) for split in ("dev", "holdout")},
        "holdout_fraction": _round(fraction),
        "skills_covered": len(covered),
        "core_skills_covered": len(set(core) & covered),
        "optional_skills_covered": len(set(optional) & covered),
    }
    return errors, stats


def _ranked_ids(prompt: str, index: SkillIndex, cfg: PlannerConfig) -> list[str]:
    ranked = rank_skills(
        prompt,
        index,
        cfg,
        graph_path=None,
        weights=None,
        rerank_model=None,
        limit=max(len(index.skills), 1),
    )
    return [item.skill_id for item in ranked]


def evaluate(cases: list[dict], index: SkillIndex, cfg: PlannerConfig) -> dict:
    """Score every case once. No timestamps: the metrics block is deterministic."""
    rows: list[dict] = []
    for case in cases:
        ranked = _ranked_ids(case["prompt"], index, cfg)
        expected = case["expected_skill"]
        top3 = ranked[:3]
        rank = ranked.index(expected) + 1 if expected in ranked else None
        rr = 1.0 / rank if rank else 0.0
        rows.append(
            {
                "id": case["id"],
                "split": case["split"],
                "prompt": case["prompt"],
                "expected": expected,
                "acceptable_top3": list(case["acceptable_top3"]),
                "hard_negatives": list(case["hard_negatives"]),
                "predicted": ranked[0] if ranked else None,
                "ranked_top3": top3,
                "rank": rank,
                "rr": rr,
                "top1": bool(ranked) and ranked[0] == expected,
                "top3": any(sid in top3 for sid in case["acceptable_top3"]),
                "top3_strict": expected in top3,
                "hard_negative_hit": bool(ranked) and ranked[0] in case["hard_negatives"],
            }
        )

    def metrics(subset: list[dict]) -> dict:
        count = len(subset)
        if count == 0:
            return {
                "cases": 0,
                "top1": 0,
                "top1_rate": 0.0,
                "top3": 0,
                "top3_rate": 0.0,
                "top3_strict": 0,
                "top3_strict_rate": 0.0,
                "mrr": 0.0,
            }
        top1 = sum(1 for row in subset if row["top1"])
        top3 = sum(1 for row in subset if row["top3"])
        strict = sum(1 for row in subset if row["top3_strict"])
        mrr = sum(row["rr"] for row in subset) / count
        return {
            "cases": count,
            "top1": top1,
            "top1_rate": _round(top1 / count),
            "top3": top3,
            "top3_rate": _round(top3 / count),
            "top3_strict": strict,
            "top3_strict_rate": _round(strict / count),
            "mrr": _round(mrr),
        }

    split_metrics = {"all": metrics(rows)}
    for split in ("dev", "holdout"):
        split_metrics[split] = metrics([row for row in rows if row["split"] == split])

    per_skill: dict[str, dict] = {}
    for skill_id in sorted(skill_ids(index)):
        own = [row for row in rows if row["expected"] == skill_id]
        per_skill[skill_id] = {
            "cases": len(own),
            "top1": sum(1 for row in own if row["top1"]),
            "top3": sum(1 for row in own if row["top3"]),
            "failures": [row["id"] for row in own if not row["top1"]],
        }

    confusion_counter: Counter = Counter(
        (row["expected"], row["predicted"])
        for row in rows
        if row["predicted"] is not None and row["predicted"] != row["expected"]
    )
    confusions = [
        [expected, predicted, count]
        for (expected, predicted), count in sorted(
            confusion_counter.items(), key=lambda item: (-item[1], item[0])
        )[:10]
    ]

    failures = [
        {
            "id": row["id"],
            "prompt": row["prompt"],
            "expected": row["expected"],
            "acceptable_top3": row["acceptable_top3"],
            "predicted": row["predicted"],
            "rank": row["rank"],
            "ranked_top3": row["ranked_top3"],
            "hard_negative_hit": row["hard_negative_hit"],
        }
        for row in rows
        if not row["top1"]
    ]
    hard_negative_hits = [
        {"id": row["id"], "expected": row["expected"], "predicted": row["predicted"]}
        for row in rows
        if row["hard_negative_hit"]
    ]

    config = {
        "semantic_enabled": bool(cfg.semantic_enabled),
        "rerank_enabled": bool(cfg.rerank_enabled),
        "graph_path": None,
        "pattern_match_weight": cfg.pattern_match_weight,
        "name_in_prompt_boost": cfg.name_in_prompt_boost,
        "cost_penalty_divisor": cfg.cost_penalty_divisor,
    }
    return {
        "metrics": split_metrics,
        "per_skill": per_skill,
        "confusions": confusions,
        "failures": failures,
        "hard_negative_hits": hard_negative_hits,
        "config": config,
    }


def default_thresholds() -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "global_drop_allowance": 0.05,
        "mrr_drop_allowance": 0.05,
        "per_skill_min_cases": 2,
        "per_skill_floor_drop": 1,
        "splits_gated": ["all", "dev", "holdout"],
        "absolute_top1_min": 0.0,
        "absolute_top3_min": 0.0,
    }


def load_thresholds(path: Path) -> dict:
    if not path.is_file():
        print(f"error: thresholds file not found: {path}", file=sys.stderr)
        raise SystemExit(2)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"error: invalid thresholds JSON: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    if data.get("schema_version") != SCHEMA_VERSION:
        print(
            "error: thresholds schema_version must be "
            f"{SCHEMA_VERSION}, got {data.get('schema_version')!r}",
            file=sys.stderr,
        )
        raise SystemExit(2)
    merged = default_thresholds()
    merged.update({key: data[key] for key in data if key in merged})
    return merged


def gate_check(result: dict, baseline: dict, thresholds: dict) -> list[str]:
    """Return human-readable gate failures. Empty list means the gate passes."""
    failures: list[str] = []
    baseline_corpus = baseline.get("corpus", {})
    current_corpus = result.get("corpus", {})
    if baseline_corpus.get("sha256") != current_corpus.get("sha256"):
        failures.append(
            "corpus changed: "
            f"{str(current_corpus.get('sha256', '?'))[:12]} != baseline "
            f"{str(baseline_corpus.get('sha256', '?'))[:12]}; review the diff and "
            "re-run --update-baseline"
        )
    baseline_metrics = baseline.get("metrics", {})
    for split in thresholds.get("splits_gated", []):
        base = baseline_metrics.get(split)
        now = result["metrics"].get(split)
        if not isinstance(base, dict) or not isinstance(now, dict):
            failures.append(f"baseline is missing metrics for split {split!r}")
            continue
        for key, allowance_key in (
            ("top1_rate", "global_drop_allowance"),
            ("top3_rate", "global_drop_allowance"),
            ("mrr", "mrr_drop_allowance"),
        ):
            allowance = float(thresholds[allowance_key])
            drop = float(base.get(key, 0.0)) - float(now.get(key, 0.0))
            if drop > allowance + 1e-9:
                failures.append(
                    f"{split}.{key} regressed by {drop:.3f} "
                    f"(baseline {base.get(key):.3f} -> {now.get(key):.3f}; "
                    f"allowed drop {allowance:.3f})"
                )

    base_per_skill = baseline.get("per_skill", {})
    current_per_skill = result["per_skill"]
    min_cases = int(thresholds.get("per_skill_min_cases", 2))
    floor_drop = int(thresholds.get("per_skill_floor_drop", 1))
    for skill_id in sorted(base_per_skill):
        base = base_per_skill[skill_id]
        now = current_per_skill.get(skill_id)
        if now is None:
            failures.append(f"per-skill floor: {skill_id} disappeared from the index")
            continue
        if int(base.get("cases", 0)) < min_cases:
            continue
        drop = int(base.get("top1", 0)) - int(now.get("top1", 0))
        if drop > floor_drop:
            failures.append(
                f"per-skill floor: {skill_id} lost {drop} top-1 hit(s) "
                f"(baseline {base.get('top1')}/{base.get('cases')} -> "
                f"{now.get('top1')}/{now.get('cases')}; allowed drop {floor_drop})"
            )

    absolute_top1 = float(thresholds.get("absolute_top1_min", 0.0))
    absolute_top3 = float(thresholds.get("absolute_top3_min", 0.0))
    all_metrics = result["metrics"]["all"]
    if absolute_top1 and all_metrics["top1_rate"] < absolute_top1:
        failures.append(
            f"absolute floor: top-1 rate {all_metrics['top1_rate']:.3f} < {absolute_top1:.3f}"
        )
    if absolute_top3 and all_metrics["top3_rate"] < absolute_top3:
        failures.append(
            f"absolute floor: top-3 rate {all_metrics['top3_rate']:.3f} < {absolute_top3:.3f}"
        )
    return failures


def _git_revision() -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    revision = proc.stdout.strip()
    return revision or "unknown"


def build_baseline(result: dict) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "tool": "foundry-route-eval",
        "corpus": result["corpus"],
        "config": result["config"],
        "metrics": result["metrics"],
        "per_skill": {
            skill_id: {
                "cases": row["cases"],
                "top1": row["top1"],
                "top3": row["top3"],
            }
            for skill_id, row in result["per_skill"].items()
        },
        "confusions": result["confusions"],
        "measured_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "revision": _git_revision(),
        "environment": {
            "python": f"{sys.version_info.major}.{sys.version_info.minor}",
            "platform": platform.system().lower() or "unknown",
        },
    }


def write_baseline(path: Path, baseline: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(baseline, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _print_run_header(result: dict) -> None:
    corpus = result["corpus"]
    splits = corpus["splits"]
    print("Routing evaluation (offline, lexical path only: no provider, no rerank)")
    print(
        f"corpus: {corpus['cases']} cases "
        f"(dev {splits['dev']}, holdout {splits['holdout']}; "
        f"holdout {corpus['holdout_fraction']:.1%})"
    )
    print(
        f"skills: {corpus['skills_covered']} covered "
        f"({corpus['core_skills_covered']} core, "
        f"{corpus['optional_skills_covered']} optional)"
    )
    print(f"corpus sha256: {corpus['sha256']}")
    print("split   cases   top-1   top-3   strict-3   MRR")


def _print_metrics(result: dict) -> None:
    for split in SPLITS:
        row = result["metrics"][split]
        print(
            f"{split:<7} {row['cases']:>5}   {row['top1_rate']:>5.1%}   "
            f"{row['top3_rate']:>5.1%}   {row['top3_strict_rate']:>6.1%}   "
            f"{row['mrr']:>5.3f}"
        )


def _print_failures(result: dict) -> None:
    failures = result["failures"]
    print()
    print(f"Per-skill top-1 misses ({len(failures)} cases):")
    by_skill: dict[str, list[dict]] = {}
    for row in failures:
        by_skill.setdefault(row["expected"], []).append(row)
    for skill_id in sorted(by_skill, key=lambda sid: (-len(by_skill[sid]), sid)):
        rows = by_skill[skill_id]
        detail = "; ".join(
            f"{row['id']} -> {row['predicted']} (rank {row['rank']})" for row in rows
        )
        print(f"  [{skill_id}] {len(rows)} miss(es): {detail}")
    if result["confusions"]:
        print()
        print("Top confusions (expected -> predicted):")
        for expected, predicted, count in result["confusions"]:
            print(f"  {count}x {expected} -> {predicted}")
    if result["hard_negative_hits"]:
        print()
        print("Hard negatives taken as top-1:")
        for row in result["hard_negative_hits"]:
            print(f"  {row['id']}: expected {row['expected']}, got {row['predicted']}")


def _corpus_result(prompts_path: Path, skills_path: Path) -> tuple[dict, list[str]]:
    cases = load_prompts(prompts_path)
    index = build_index(skills_path, strict=False)
    errors, stats = validate_corpus(cases, index, source=str(prompts_path.name))
    stats["sha256"] = corpus_digest(prompts_path)
    try:
        stats["path"] = prompts_path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        stats["path"] = prompts_path.name
    cfg = PlannerConfig(semantic_enabled=False, rerank_enabled=False)
    result = evaluate(cases, index, cfg)
    result["corpus"] = stats
    return result, errors + [f"index warning: {warn}" for warn in index.warnings]


def _print_gate(failures: list[str]) -> None:
    print()
    if failures:
        print("GATE FAILED:")
        for failure in failures:
            print(f"  - {failure}")
    else:
        print("GATE PASSED: routing metrics meet the regression thresholds.")


def _self_test(prompts_path: Path, skills_path: Path) -> int:
    checks: list[str] = []
    cases = load_prompts(prompts_path)
    index = build_index(skills_path, strict=False)
    errors, stats = validate_corpus(cases, index)
    if errors:
        print("self-test failed: corpus validation")
        for error in errors:
            print(f"  - {error}")
        return 1
    checks.append(f"corpus contract ({stats['cases']} cases)")

    cfg = PlannerConfig(semantic_enabled=False, rerank_enabled=False)
    first = evaluate(cases, index, cfg)
    second = evaluate(cases, index, cfg)
    if first["metrics"] != second["metrics"]:
        print("self-test failed: evaluation is not deterministic")
        return 1
    checks.append("deterministic metrics across two runs")

    if json.dumps(first, sort_keys=True) != json.dumps(second, sort_keys=True):
        print("self-test failed: JSON serialisation is not stable")
        return 1
    checks.append("stable JSON serialisation")

    if "litellm" in sys.modules or "sentence_transformers" in sys.modules:
        print("self-test failed: a provider or semantic module was imported")
        return 1
    checks.append("no provider or semantic import")

    digest = corpus_digest(prompts_path)
    first["corpus"] = {"sha256": digest}
    perfect = {
        "corpus": {"sha256": digest},
        "metrics": {split: {"top1_rate": 1.0, "top3_rate": 1.0, "mrr": 1.0} for split in SPLITS},
        "per_skill": {skill_id: {"cases": 2, "top1": 2} for skill_id in skill_ids(index)},
    }
    thresholds = default_thresholds()
    failing = gate_check(first, perfect, thresholds)
    if not any("regressed" in failure for failure in failing):
        print("self-test failed: gate did not detect a simulated regression")
        return 1
    checks.append("gate detects a simulated regression")

    matching = {
        "corpus": {"sha256": digest},
        "metrics": first["metrics"],
        "per_skill": {
            skill_id: {"cases": row["cases"], "top1": row["top1"]}
            for skill_id, row in first["per_skill"].items()
        },
    }
    if gate_check(first, matching, thresholds):
        print("self-test failed: gate rejected an unchanged baseline")
        return 1
    checks.append("gate passes an unchanged baseline")

    stale = dict(matching)
    stale["corpus"] = {"sha256": "0" * 64}
    if not gate_check(first, stale, thresholds):
        print("self-test failed: gate ignored a corpus hash change")
        return 1
    checks.append("gate detects a corpus hash change")

    print("self-test ok:")
    for check in checks:
        print(f"  - {check}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Offline routing evaluation for the skill corpus.",
    )
    parser.add_argument("--prompts", type=Path, default=DEFAULT_PROMPTS)
    parser.add_argument("--skills", type=Path, default=DEFAULT_SKILLS)
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument("--thresholds", type=Path, default=DEFAULT_THRESHOLDS)
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    parser.add_argument("--check", action="store_true", help="fail on a metric regression")
    parser.add_argument(
        "--update-baseline",
        action="store_true",
        help="rewrite the committed baseline from this run",
    )
    parser.add_argument("--self-test", action="store_true", help="run offline self-checks")
    parser.add_argument("--strict-corpus", action="store_true", help="exit 2 on any index warning")
    args = parser.parse_args(argv)

    if args.self_test:
        return _self_test(args.prompts, args.skills)

    if args.update_baseline and args.check:
        print("error: --update-baseline cannot be combined with --check", file=sys.stderr)
        return 2

    result, warnings = _corpus_result(args.prompts, args.skills)
    corpus_errors = [w for w in warnings if not w.startswith("index warning:")]
    index_warnings = [w for w in warnings if w.startswith("index warning:")]
    if corpus_errors:
        print("corpus validation failed:", file=sys.stderr)
        for error in corpus_errors:
            print(f"  - {error}", file=sys.stderr)
        return 2
    if index_warnings and args.strict_corpus:
        print("index warnings:", file=sys.stderr)
        for warning in index_warnings:
            print(f"  - {warning}", file=sys.stderr)
        return 2

    gate_failures: list[str] = []
    gate_ran = False
    if args.check:
        gate_ran = True
        if not args.baseline.is_file():
            print(f"error: baseline not found: {args.baseline}", file=sys.stderr)
            return 2
        try:
            baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            print(f"error: invalid baseline JSON: {exc}", file=sys.stderr)
            return 2
        thresholds = load_thresholds(args.thresholds)
        gate_failures = gate_check(result, baseline, thresholds)

    if args.update_baseline:
        write_baseline(args.baseline, build_baseline(result))

    if args.json:
        payload = dict(result)
        if gate_ran:
            payload["gate"] = {
                "passed": not gate_failures,
                "failures": gate_failures,
                "baseline": args.baseline.name,
            }
        print(json.dumps(payload, indent=2))
    else:
        _print_run_header(result)
        _print_metrics(result)
        _print_failures(result)
        if gate_ran:
            _print_gate(gate_failures)
        if index_warnings:
            print()
            print(f"index warnings: {len(index_warnings)}")
            for warning in index_warnings[:10]:
                print(f"  - {warning}")
        if args.update_baseline:
            print()
            print(f"baseline written: {args.baseline}")

    if gate_ran and gate_failures:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
