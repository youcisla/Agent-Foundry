"""InvocationPolicy: the single resolved invocation for every caller.

Every entry point resolves model chain, policy mode, attestation, budgets,
content-retention settings, error bounds, prompt contract and project identity
here. Callers then either run the shared stages in agent_foundry.executor or
map their own transport/session concerns. Late-added options (for example
content retention) live here and nowhere else.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .config import Config
from .logging_db import current_project_id
from .model_catalog import resolve_model

# Manifest written by the installer/attestation tooling next to the skills.
ATTEST_MANIFEST_NAME = ".agent-foundry-installed.json"

# The option keys execute() understands. Kept explicit so a new setting cannot
# be threaded through one caller and silently ignored by another.
OPTION_KEYS: tuple[str, ...] = (
    "prompt_contract_enabled",
    "perf_cache_enabled",
    "perf_cache_ttl_seconds",
    "adaptive_retries",
    "adaptive_retries_min_samples",
    "adaptive_retries_min_queue_depth",
    "max_attempts",
    "spill_enabled",
    "spill_root",
    "output_preview_chars",
    "error_max_chars",
    "per_call_token_budget",
    "persist_content",
    "queue_depth",
    "session_id",
)


def _first(value: Any, default: Any) -> Any:
    """Treat None as absent; False, 0 and empty strings are real values."""
    return default if value is None else value


def resolve_model_chain(model: str, fallbacks: list[str] | None) -> list[str]:
    """Resolve the primary model and fallbacks to canonical IDs, deduplicated."""
    chain: list[str] = []
    for name in [model, *(fallbacks or [])]:
        resolved = resolve_model(name)
        if resolved and resolved not in chain:
            chain.append(resolved)
    return chain or [resolve_model(model)]


def request_digest(request: Any, policy: InvocationPolicy) -> str:
    """Digest the request payload plus invocation identity for idempotency.

    volatile fields (request id, confirmation flag) are excluded so a confirmed
    retry of the same request matches; policy settings that change the work
    (model chain, policy mode, budgets) are included, so a config change is a
    new request rather than a silent replay.
    """
    if hasattr(request, "model_dump"):
        payload: Any = request.model_dump(mode="json")
    elif isinstance(request, dict):
        payload = dict(request)
    else:  # pragma: no cover - callers pass request models
        payload = {"repr": repr(request)}
    if isinstance(payload, dict):
        payload.pop("request_id", None)
        payload.pop("force", None)
    identity = {
        "model_chain": list(policy.model_chain),
        "policy_mode": policy.policy_mode,
        "attest_strict": policy.attest_strict,
        "prompt_contract_enabled": policy.prompt_contract_enabled,
        "per_call_token_budget": policy.per_call_token_budget,
    }
    material = json.dumps({"payload": payload, "identity": identity}, sort_keys=True, default=str)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class InvocationPolicy:
    """Resolved invocation settings shared by execute, loop, resume and eval.

    The options dict is the historical shape consumed by the executor; keep it
    derived from the fields so transports cannot hand-assemble a subset again.
    """

    model_chain: tuple[str, ...]
    fallback_prompt: str | None = None
    policy_mode: str = "off"
    attest_manifest: Path | None = None
    attest_key_path: Path | None = None
    attest_strict: bool = False
    timeout_seconds: int = 120
    max_tokens: int = 0
    retries: int = 2
    per_call_token_budget: int = 0
    max_attempts: int = 3
    adaptive_retries: bool = False
    adaptive_retries_min_samples: int = 10
    adaptive_retries_min_queue_depth: int = 2
    prompt_contract_enabled: bool = True
    perf_cache_enabled: bool = False
    perf_cache_ttl_seconds: int = 3600
    spill_enabled: bool = True
    spill_root: str | None = None
    output_preview_chars: int = 8000
    error_max_chars: int = 1000
    persist_content: bool = True
    project_id: str | None = None
    queue_depth: int = 0
    session_id: int | None = None
    request_id: str | None = None

    @property
    def primary_model(self) -> str:
        return self.model_chain[0] if self.model_chain else resolve_model(None)

    @property
    def fallback_models(self) -> tuple[str, ...]:
        return self.model_chain[1:]

    def with_session(self, session_id: int | None) -> InvocationPolicy:
        return replace(self, session_id=session_id)

    def with_request(self, request_id: str | None) -> InvocationPolicy:
        return replace(self, request_id=request_id)

    def to_options(self) -> dict[str, Any]:
        """Return the option dict execute() consumes (one derived copy)."""
        return {
            "prompt_contract_enabled": self.prompt_contract_enabled,
            "perf_cache_enabled": self.perf_cache_enabled,
            "perf_cache_ttl_seconds": self.perf_cache_ttl_seconds,
            "adaptive_retries": self.adaptive_retries,
            "adaptive_retries_min_samples": self.adaptive_retries_min_samples,
            "adaptive_retries_min_queue_depth": (self.adaptive_retries_min_queue_depth),
            "max_attempts": self.max_attempts,
            "spill_enabled": self.spill_enabled,
            "spill_root": self.spill_root,
            "output_preview_chars": self.output_preview_chars,
            "error_max_chars": self.error_max_chars,
            "per_call_token_budget": self.per_call_token_budget,
            "persist_content": self.persist_content,
            "queue_depth": self.queue_depth,
            "session_id": self.session_id,
        }

    @classmethod
    def from_legacy(
        cls,
        *,
        model_chain: list[str],
        fallback_prompt: str | None,
        timeout_seconds: int,
        max_tokens: int,
        retries: int,
        policy_mode: str,
        project_id: str | None,
        attest_manifest: Path | None,
        attest_key_path: Path | None,
        attest_strict: bool,
        options: dict | None,
    ) -> InvocationPolicy:
        """Resolve an execute() call that passed explicit keyword arguments.

        daemon/MCP/CLI keep calling execute() with explicit arguments; this keeps
        their behavior byte-identical while routing them through the policy.
        """
        opts = dict(options or {})
        return cls(
            model_chain=tuple(model_chain),
            fallback_prompt=fallback_prompt,
            policy_mode=policy_mode,
            attest_manifest=attest_manifest,
            attest_key_path=attest_key_path,
            attest_strict=attest_strict,
            timeout_seconds=timeout_seconds,
            max_tokens=max_tokens,
            retries=retries,
            per_call_token_budget=int(_first(opts.get("per_call_token_budget"), 0)),
            max_attempts=int(_first(opts.get("max_attempts"), 3)),
            adaptive_retries=bool(_first(opts.get("adaptive_retries"), False)),
            adaptive_retries_min_samples=int(_first(opts.get("adaptive_retries_min_samples"), 10)),
            adaptive_retries_min_queue_depth=int(
                _first(opts.get("adaptive_retries_min_queue_depth"), 2)
            ),
            prompt_contract_enabled=bool(_first(opts.get("prompt_contract_enabled"), True)),
            perf_cache_enabled=bool(_first(opts.get("perf_cache_enabled"), False)),
            perf_cache_ttl_seconds=int(_first(opts.get("perf_cache_ttl_seconds"), 3600)),
            spill_enabled=bool(_first(opts.get("spill_enabled"), True)),
            spill_root=opts.get("spill_root"),
            output_preview_chars=int(_first(opts.get("output_preview_chars"), 8000)),
            error_max_chars=int(_first(opts.get("error_max_chars"), 1000)),
            persist_content=bool(_first(opts.get("persist_content"), True)),
            project_id=project_id,
            queue_depth=int(_first(opts.get("queue_depth"), 0)),
            session_id=opts.get("session_id"),
        )


def build_invocation(
    cfg: Config,
    request: Any = None,
    *,
    model: str | None = None,
    project_id: str | None = None,
    queue_depth: int = 0,
    session_id: int | None = None,
    options: dict | None = None,
) -> InvocationPolicy:
    """Resolve the one policy for an entry point from config plus request.

    request may be an ExecuteRequest, LoopRequest, LoopResumeRequest or any
    object exposing model, fallback_models, project_id and request_id; unknown
    attributes fall back to config values.
    """
    core = cfg.core
    opts = dict(options or {})

    requested_model = _first(getattr(request, "model", None), None)
    resolved_model = model or requested_model or core.default_llm

    requested_fallbacks = getattr(request, "fallback_models", None)
    fallbacks = (
        list(requested_fallbacks) if requested_fallbacks is not None else list(core.fallback_llms)
    )
    chain = resolve_model_chain(resolved_model, fallbacks)

    requested_project = _first(getattr(request, "project_id", None), None)
    resolved_project = project_id or requested_project or current_project_id(None)
    request_id = _first(getattr(request, "request_id", None), None)

    skills_dir = Path(_first(core.skills_dir, "~/.config/agent-foundry/skills"))
    key_path = Path(_first(core.attest_key_path, "~/.config/agent-foundry/attest.key")).expanduser()
    strict = bool(_first(opts.get("attest_strict"), core.attest_strict))
    if "attest_manifest" in opts:
        manifest = Path(opts["attest_manifest"])
    elif strict:
        manifest = skills_dir.expanduser() / ATTEST_MANIFEST_NAME
    else:
        manifest = None

    return InvocationPolicy(
        model_chain=tuple(chain),
        fallback_prompt=cfg.fallback_system_prompt,
        policy_mode=str(_first(opts.get("policy_mode"), core.policy_mode)),
        attest_manifest=manifest,
        attest_key_path=(Path(opts["attest_key_path"]) if "attest_key_path" in opts else key_path),
        attest_strict=strict,
        timeout_seconds=int(_first(opts.get("timeout_seconds"), core.executor_timeout_seconds)),
        max_tokens=int(_first(opts.get("max_tokens"), core.executor_max_tokens)),
        retries=int(_first(opts.get("retries"), core.executor_retries)),
        per_call_token_budget=int(
            _first(opts.get("per_call_token_budget"), core.per_call_token_budget)
        ),
        max_attempts=int(_first(opts.get("max_attempts"), core.max_attempts)),
        adaptive_retries=bool(_first(opts.get("adaptive_retries"), core.adaptive_retries)),
        adaptive_retries_min_samples=int(
            _first(
                opts.get("adaptive_retries_min_samples"),
                core.adaptive_retries_min_samples,
            )
        ),
        adaptive_retries_min_queue_depth=int(
            _first(
                opts.get("adaptive_retries_min_queue_depth"),
                core.adaptive_retries_min_queue_depth,
            )
        ),
        prompt_contract_enabled=bool(
            _first(opts.get("prompt_contract_enabled"), core.prompt_contract_enabled)
        ),
        perf_cache_enabled=bool(_first(opts.get("perf_cache_enabled"), core.perf_cache_enabled)),
        perf_cache_ttl_seconds=int(
            _first(opts.get("perf_cache_ttl_seconds"), core.perf_cache_ttl_seconds)
        ),
        spill_enabled=bool(_first(opts.get("spill_enabled"), core.spill_enabled)),
        spill_root=_first(opts.get("spill_root"), core.spill_root or None),
        output_preview_chars=int(
            _first(opts.get("output_preview_chars"), core.output_preview_chars)
        ),
        error_max_chars=int(_first(opts.get("error_max_chars"), core.error_max_chars)),
        persist_content=bool(
            _first(opts.get("persist_content"), getattr(core, "persist_content", True))
        ),
        project_id=resolved_project,
        queue_depth=int(_first(opts.get("queue_depth"), queue_depth)),
        session_id=_first(opts.get("session_id"), session_id),
        request_id=request_id,
    )
