"""Honest paired skill evaluation: same task with and without a skill.

The harness answers "did the skill help?" only with paired, denominator-correct
evidence; otherwise it reports an explicit insufficient-evidence status instead
of a lift number.

Task file format (JSON array; every task needs a deterministic verifier for
scoring):

    [
      {"id": "t1", "prompt": "...", "skill": "api-design",
       "expect": {"kind": "contains", "value": "pagination"}},
      {"id": "t2", "prompt": "...", "expect": {"kind": "regex",
       "value": "^OK: [0-9]+$"}}
    ]

Verifier kinds (offline, deterministic, no shell): contains, equals,
startswith, endswith, regex. A missing verifier makes the task unscored for
both arms; it can never become a pass. Legacy task files may carry a shell
`verify` command instead; that is honoured only when `allow_shell` is set
and is recorded as verifier kind "shell" (treat task files as executable code).

Arms are alternated by task index (even: with-skill first, odd: without-skill
first) so no arm always runs first. Rates are computed over the same paired,
scored task ids in both arms; unscored tasks and provider failures never enter
a denominator and never count as failures.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Config
from .executor import execute
from .indexer import GENERIC_REASONING_ID, GENERIC_REASONING_SYSTEM_PROMPT, get_index_cached
from .invocation import build_invocation
from .models import ExecuteRequest

SCHEMA_VERSION = 1
DEFAULT_MIN_PAIRED_SAMPLE = 8
DEFAULT_ARTIFACT_DIR = Path("data") / "evals"
VERIFIER_KINDS = ("contains", "equals", "startswith", "endswith", "regex")
ARM_WITH = "with_skill"
ARM_WITHOUT = "no_skill"


def _verify(command: str, output: str, *, allow_shell: bool = False) -> bool | None:
    """Legacy shell verifier: exit code 0 passes. Kept for old task files."""
    if not command:
        return None
    try:
        if allow_shell:
            proc = subprocess.run(
                command,
                shell=True,
                check=False,
                input=output,
                text=True,
                capture_output=True,
                timeout=60,
            )
            return proc.returncode == 0

        # Safe subset: && chains, each command split with shlex. No shell
        # metacharacters, pipes, or redirection unless allow_shell is set.
        for part in command.split("&&"):
            argv = shlex.split(part.strip(), posix=True)
            if not argv:
                continue
            proc = subprocess.run(
                argv,
                shell=False,
                check=False,
                input=output,
                text=True,
                capture_output=True,
                timeout=60,
            )
            if proc.returncode != 0:
                return False
        return True
    except Exception:
        return False


def _coerce_expect(spec: Any) -> tuple[str, str, bool] | None:
    """Normalise a deterministic verifier spec to (kind, value, case_sensitive)."""
    if isinstance(spec, str):
        for kind in VERIFIER_KINDS:
            prefix = kind + ":"
            if spec.startswith(prefix):
                return kind, spec[len(prefix) :], False
        return None
    if isinstance(spec, dict):
        kind = str(spec.get("kind") or "contains").strip().lower()
        value = spec.get("value")
        case_sensitive = bool(spec.get("case_sensitive", False))
        if kind not in VERIFIER_KINDS or not isinstance(value, str):
            return None
        return kind, value, case_sensitive
    return None


def verify_output(spec: Any, output: str) -> tuple[bool | None, str | None]:
    """Deterministic verifier. Returns (pass, error); None means unscored."""
    if spec is None:
        return None, "no verifier declared"
    normalised = _coerce_expect(spec)
    if normalised is None:
        return None, "invalid verifier spec"
    kind, value, case_sensitive = normalised
    haystack = output if case_sensitive else output.lower()
    needle = value if case_sensitive else value.lower()
    if kind == "contains":
        passed = needle in haystack
    elif kind == "equals":
        passed = haystack == needle
    elif kind == "startswith":
        passed = haystack.startswith(needle)
    elif kind == "endswith":
        passed = haystack.endswith(needle)
    else:  # regex
        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            passed = re.search(value, output, flags) is not None
        except re.error as exc:
            return None, f"invalid regex: {exc}"
    return bool(passed), None


def _verifier_for_task(task: dict, *, allow_shell: bool) -> tuple[Any, str]:
    """Return (spec, kind) where kind is deterministic|shell|none."""
    expect = task.get("expect")
    if expect is not None:
        return expect, "deterministic"
    verify = task.get("verify")
    if verify:
        return str(verify), "shell" if allow_shell else "none"
    return None, "none"


def _evaluate_arm(
    response: Any,
    *,
    spec: Any,
    verifier_kind: str,
    allow_shell: bool,
) -> dict[str, Any]:
    """Classify one arm outcome without ever turning a failure into a pass."""
    record: dict[str, Any] = {
        "success": bool(response.success),
        "cost_usd": float(response.cost_usd),
        "cost_status": response.cost_status,
        "model": response.model,
        "failure_kind": response.failure_kind,
        "tokens_used": int(response.tokens_used),
    }
    if not response.success:
        record.update(state="provider_failure", verifier_error=None)
        return record
    if verifier_kind == "deterministic":
        passed, verifier_error = verify_output(spec, response.output)
    elif verifier_kind == "shell":
        passed = _verify(str(spec), response.output, allow_shell=allow_shell)
        verifier_error = None if passed is not None else "no verifier declared"
    else:
        passed, verifier_error = None, "no verifier declared"
    if passed is None:
        record.update(state="unscored", verifier_error=verifier_error)
    else:
        record.update(state="pass" if passed else "fail", verifier_error=None)
    return record


def _run_arm(
    cfg: Config,
    skill_paths: dict[str, str],
    hashes: dict[str, str],
    db_path: Path | None,
    model: str | None,
    skill_id: str,
    prompt: str,
    *,
    seed: int | None = None,
    temperature: float | None = None,
) -> Any:
    """Run one eval arm through the same invocation policy as every caller."""
    request = ExecuteRequest(
        skill_id=skill_id,
        prompt=prompt,
        force=True,
        seed=seed,
        temperature=temperature,
    )
    policy = build_invocation(cfg, request, model=model)
    return execute(
        request,
        model=policy.primary_model,
        skill_paths=skill_paths,
        db_path=db_path,
        skill_hashes=hashes,
        policy=policy,
    )


def _count_states(records: list[dict[str, Any]]) -> dict[str, int]:
    counters = {"pass": 0, "fail": 0, "unscored": 0, "provider_failure": 0}
    for record in records:
        state = record.get("state")
        if state in counters:
            counters[state] += 1
    counters["total"] = len(records)
    return counters


def _aggregate_cost(records: list[dict[str, Any]]) -> dict[str, Any]:
    total = round(sum(float(r.get("cost_usd") or 0.0) for r in records), 6)
    statuses = {r.get("cost_status") or "unknown" for r in records}
    if "unknown" in statuses or not records:
        status = "unknown"
    elif "estimated" in statuses:
        status = "estimated"
    else:
        status = "reported"
    return {"total_usd": total, "cost_status": status}


def _arm_hash(hashes: dict[str, str], skill_ids: list[str]) -> str:
    material = "|".join(f"{sid}:{hashes.get(sid, '')}" for sid in sorted(set(skill_ids)))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _no_skill_hash() -> str:
    return hashlib.sha256(GENERIC_REASONING_SYSTEM_PROMPT.encode("utf-8")).hexdigest()


def _git_revision() -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        return proc.stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def _task_id(task: dict, index: int) -> str:
    value = task.get("id")
    return str(value) if value not in (None, "") else f"task-{index + 1}"


def _validate_tasks(raw: Any) -> list[dict]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("task file must be a non-empty JSON array")
    seen: set[str] = set()
    tasks: list[dict] = []
    for index, task in enumerate(raw):
        if not isinstance(task, dict):
            raise ValueError(f"task {index}: must be a JSON object")
        if not str(task.get("prompt") or "").strip():
            raise ValueError(f"task {index}: prompt is required")
        task_id = _task_id(task, index)
        if task_id in seen:
            raise ValueError(f"task {index}: duplicate task id {task_id!r}")
        seen.add(task_id)
        tasks.append(task)
    return tasks


def _settings(
    cfg: Config,
    *,
    model: str | None,
    seed: int | None,
    temperature: float | None,
    min_paired_sample: int,
    allow_shell: bool,
) -> dict[str, Any]:
    return {
        "model": model or cfg.core.default_llm,
        "seed": seed,
        "temperature": temperature,
        "policy_mode": str(cfg.core.policy_mode),
        "prompt_contract_enabled": bool(cfg.core.prompt_contract_enabled),
        "per_call_token_budget": int(cfg.core.per_call_token_budget),
        "executor_timeout_seconds": int(cfg.core.executor_timeout_seconds),
        "executor_max_tokens": int(cfg.core.executor_max_tokens),
        "executor_retries": int(cfg.core.executor_retries),
        "verifier": "deterministic (+legacy shell only when allow_shell)",
        "allow_shell": bool(allow_shell),
        "min_paired_sample": int(min_paired_sample),
        "order": "alternating by task index (even: with_skill first)",
    }


def run_eval(
    tasks_path: Path,
    *,
    cfg: Config,
    model: str | None = None,
    db_path: Path | None = None,
    allow_shell: bool = False,
    min_paired_sample: int = DEFAULT_MIN_PAIRED_SAMPLE,
    seed: int | None = None,
    temperature: float | None = None,
    artifact_dir: Path | None = None,
    write_artifact: bool = True,
    run_id: str | None = None,
    revision: str | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Run both arms under identical settings and report honest evidence."""
    idx = get_index_cached(
        Path(cfg.core.index_path).expanduser(),
        ttl_seconds=cfg.core.index_cache_ttl_seconds,
    )
    if idx is None:
        raise RuntimeError("No skill index. Run `agent-foundry index` first.")
    tasks = _validate_tasks(json.loads(Path(tasks_path).read_text(encoding="utf-8")))
    if min_paired_sample < 1:
        raise ValueError("min_paired_sample must be >= 1")

    hashes = {s.id: s.sha256 for s in idx.skills}
    revision = revision or _git_revision()
    created_at = created_at or datetime.now(timezone.utc).isoformat()
    run_id = run_id or (
        f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-"
        f"{hashlib.sha256(str(tasks_path).encode()).hexdigest()[:8]}"
    )

    results: list[dict[str, Any]] = []
    with_records: list[dict[str, Any]] = []
    without_records: list[dict[str, Any]] = []
    for index, task in enumerate(tasks):
        prompt = str(task["prompt"])
        task_skill = str(task.get("skill") or GENERIC_REASONING_ID)
        spec, verifier_kind = _verifier_for_task(task, allow_shell=allow_shell)
        order = [ARM_WITH, ARM_WITHOUT] if index % 2 == 0 else [ARM_WITHOUT, ARM_WITH]
        responses: dict[str, Any] = {}
        for arm in order:
            skill_id = task_skill if arm == ARM_WITH else GENERIC_REASONING_ID
            responses[arm] = _run_arm(
                cfg,
                idx.skill_paths,
                hashes,
                db_path,
                model,
                skill_id,
                prompt,
                seed=seed,
                temperature=temperature,
            )
        with_record = _evaluate_arm(
            responses[ARM_WITH],
            spec=spec,
            verifier_kind=verifier_kind,
            allow_shell=allow_shell,
        )
        without_record = _evaluate_arm(
            responses[ARM_WITHOUT],
            spec=spec,
            verifier_kind=verifier_kind,
            allow_shell=allow_shell,
        )
        with_records.append(with_record)
        without_records.append(without_record)
        results.append(
            {
                "id": _task_id(task, index),
                "skill": task_skill,
                "order": order,
                "verifier_kind": verifier_kind,
                "scored": with_record["state"] in ("pass", "fail")
                and without_record["state"] in ("pass", "fail"),
                "with_skill": with_record,
                "no_skill": without_record,
                "with_skill_pass": (
                    True
                    if with_record["state"] == "pass"
                    else False
                    if with_record["state"] == "fail"
                    else None
                ),
                "no_skill_pass": (
                    True
                    if without_record["state"] == "pass"
                    else False
                    if without_record["state"] == "fail"
                    else None
                ),
                "with_skill_cost_usd": with_record["cost_usd"],
                "no_skill_cost_usd": without_record["cost_usd"],
            }
        )

    paired = [r for r in results if r["scored"]]
    with_counters = _count_states(with_records)
    without_counters = _count_states(without_records)
    paired_count = len(paired)
    with_pass = sum(1 for r in paired if r["with_skill"]["state"] == "pass")
    without_pass = sum(1 for r in paired if r["no_skill"]["state"] == "pass")
    with_rate = round(with_pass / paired_count, 3) if paired_count else None
    without_rate = round(without_pass / paired_count, 3) if paired_count else None

    reasons: list[str] = []
    if with_counters["provider_failure"] or without_counters["provider_failure"]:
        reasons.append("provider_failure_in_arm")
    if any(r["verifier_kind"] == "deterministic" for r in results) is False:
        reasons.append("no_deterministic_verifier")
    if any(
        r["with_skill"]["state"] == "unscored"
        and r["no_skill"]["state"] == "unscored"
        and r["with_skill"].get("verifier_error") == "invalid verifier spec"
        for r in results
    ):
        reasons.append("invalid_verifier")
    if paired_count < min_paired_sample:
        reasons.append("sample_below_minimum")
    insufficient = bool(reasons)
    status = "insufficient_evidence" if insufficient else "valid"
    lift = (
        round(with_rate - without_rate, 3)
        if not insufficient and with_rate is not None and without_rate is not None
        else None
    )

    cost: dict[str, Any] = {
        "with_skill": _aggregate_cost([r["with_skill"] for r in results]),
        "no_skill": _aggregate_cost([r["no_skill"] for r in results]),
    }
    cost["total_usd"] = round(cost["with_skill"]["total_usd"] + cost["no_skill"]["total_usd"], 6)
    statuses = {cost["with_skill"]["cost_status"], cost["no_skill"]["cost_status"]}
    cost["cost_status"] = (
        "unknown"
        if "unknown" in statuses
        else "estimated"
        if "estimated" in statuses
        else "reported"
    )

    with_skill_ids = sorted({r["skill"] for r in results if r["skill"] != GENERIC_REASONING_ID})
    artifact = build_artifact(
        results=results,
        with_counters=with_counters,
        without_counters=without_counters,
        paired_count=paired_count,
        with_pass=with_pass,
        without_pass=without_pass,
        cost=cost,
        status=status,
        reasons=reasons,
        settings=_settings(
            cfg,
            model=model,
            seed=seed,
            temperature=temperature,
            min_paired_sample=min_paired_sample,
            allow_shell=allow_shell,
        ),
        run_id=run_id,
        revision=revision,
        created_at=created_at,
        tasks_path=str(tasks_path),
        task_ids=[r["id"] for r in results],
        with_skill_ids=with_skill_ids,
        hashes=hashes,
    )
    artifact_path: Path | None = None
    if write_artifact:
        artifact_path = Path(artifact_dir or DEFAULT_ARTIFACT_DIR) / f"{run_id}.json"
        _write_artifact(artifact_path, artifact)

    result: dict[str, Any] = {
        "status": status,
        "insufficient_evidence": insufficient,
        "reasons": reasons,
        "scored": paired_count,
        "with_skill_pass_rate": with_rate,
        "no_skill_pass_rate": without_rate,
        "skill_lift": lift,
        "counters": {"with_skill": with_counters, "no_skill": without_counters},
        "pairs": {
            "both_pass": sum(
                1
                for r in paired
                if r["with_skill"]["state"] == "pass" and r["no_skill"]["state"] == "pass"
            ),
            "both_fail": sum(
                1
                for r in paired
                if r["with_skill"]["state"] == "fail" and r["no_skill"]["state"] == "fail"
            ),
            "with_only": sum(
                1
                for r in paired
                if r["with_skill"]["state"] == "pass" and r["no_skill"]["state"] == "fail"
            ),
            "without_only": sum(
                1
                for r in paired
                if r["with_skill"]["state"] == "fail" and r["no_skill"]["state"] == "pass"
            ),
        },
        "cost": cost,
        "total_cost_usd": cost["total_usd"],
        "settings": artifact["settings"],
        "artifact_path": str(artifact_path) if artifact_path else None,
        "run_id": run_id,
        "tasks": results,
    }
    return result


def build_artifact(
    *,
    results: list[dict[str, Any]],
    with_counters: dict[str, int],
    without_counters: dict[str, int],
    paired_count: int,
    with_pass: int,
    without_pass: int,
    cost: dict[str, Any],
    status: str,
    reasons: list[str],
    settings: dict[str, Any],
    run_id: str,
    revision: str,
    created_at: str,
    tasks_path: str,
    task_ids: list[str],
    with_skill_ids: list[str],
    hashes: dict[str, str],
) -> dict[str, Any]:
    """Build the reproducible eval artifact (pure; no clock or git reads)."""
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "created_at": created_at,
        "revision": revision,
        "tasks_path": tasks_path,
        "task_ids": list(task_ids),
        "settings": settings,
        "arms": {
            "with_skill": {
                "kind": "skill",
                "skills": list(with_skill_ids),
                "hash": _arm_hash(hashes, with_skill_ids),
            },
            "no_skill": {
                "kind": "generic-reasoning",
                "skills": [],
                "hash": _no_skill_hash(),
            },
        },
        "status": status,
        "reasons": list(reasons),
        "counters": {"with_skill": dict(with_counters), "no_skill": dict(without_counters)},
        "paired": {
            "scored": paired_count,
            "with_pass": with_pass,
            "without_pass": without_pass,
            "with_rate": round(with_pass / paired_count, 3) if paired_count else None,
            "without_rate": round(without_pass / paired_count, 3) if paired_count else None,
            "lift": (
                round((with_pass - without_pass) / paired_count, 3)
                if status == "valid" and paired_count
                else None
            ),
        },
        "cost": dict(cost),
        "results": [
            {
                "id": r["id"],
                "skill": r["skill"],
                "order": list(r["order"]),
                "verifier_kind": r["verifier_kind"],
                "scored": bool(r["scored"]),
                "with_skill": dict(r["with_skill"]),
                "no_skill": dict(r["no_skill"]),
            }
            for r in results
        ],
    }


def _write_artifact(path: Path, artifact: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(artifact, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)
    return path
