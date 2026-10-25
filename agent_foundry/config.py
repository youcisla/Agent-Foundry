"""Config management: ~/.config/agent-foundry/config.toml."""

from __future__ import annotations

import dataclasses
import os
import sys

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # Python 3.10 (tomli is a conditional dependency)
    import tomli as tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .model_catalog import DEFAULT_MODEL

CONFIG_PATH = Path.home() / ".config" / "agent-foundry" / "config.toml"
LOG_DB_PATH = Path.home() / ".config" / "agent-foundry" / "executions.db"
INDEX_CACHE_TTL_DEFAULT = 60  # seconds
SCHEMA_VERSION = 1  # bumped on any config-shape change; reject mismatches on load

DEFAULT_CONFIG = """# Agent Foundry configuration
# Edit this file to tune the orchestrator.

[core]
skills_dir = "~/.config/agent-foundry/skills"
index_path = "~/.config/agent-foundry/skills-index.json"
default_llm = "claude-sonnet-5-5"
fallback_llms = []
token_budget = 100000
daemon_port = 8765
daemon_trusted_hosts = ["localhost", "127.0.0.1", "::1"]
daemon_allow_remote = false
daemon_token_path = "~/.config/agent-foundry/daemon.token"
index_cache_ttl_seconds = 60
harness_type = "claude-code"
executor_timeout_seconds = 120
executor_max_tokens = 0
executor_retries = 2
attest_strict = false
attest_key_path = "~/.config/agent-foundry/attest.key"
policy_mode = "warn"
prompt_contract_enabled = true
strict_config = false
output_preview_chars = 8000
error_max_chars = 1000
perf_cache_enabled = false
perf_cache_ttl_seconds = 3600
perf_cache_max_rows = 5000
adaptive_retries = false
adaptive_retries_min_samples = 10
adaptive_retries_min_queue_depth = 2
max_attempts = 3
max_history_tokens = 4000
history_keep_turns = 4
spill_enabled = true
spill_root = ""
judge_timeout_seconds = 30
judge_retries = 1
judge_escalation_threshold = 0.75
judge_escalation_model = ""
per_call_token_budget = 0
retention_days = 0
# Concurrent /execute and /loop requests the daemon accepts before it answers
# 503 + Retry-After. Lower it on a small machine; 0 is not supported.
daemon_max_concurrency = 8

[planner]
# Score added per matched trigger pattern (regex).
pattern_match_weight = 0.3
# Score added if skill name or description appears in the prompt.
name_in_prompt_boost = 0.2
# Larger value = weaker cost penalty in the ranker.
cost_penalty_divisor = 5000.0
# Default top-N returned by /plan.
max_results = 5
# Semantic fallback (optional; requires the `semantic` extra).
semantic_enabled = false
semantic_model = "all-MiniLM-L6-v2"
semantic_weight = 0.35
rerank_enabled = false
rerank_top_k = 10

# System prompt for the generic-reasoning fallback skill.
# Edit to override the built-in default.
# fallback_system_prompt = "You are a helpful assistant..."
"""


def _toml_value(value: Any) -> str:
    """Render scalar and string-list values as TOML literals."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        escaped = (
            value.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\n")
            .replace("\r", "\\r")
            .replace("\t", "\\t")
        )
        return '"' + escaped + '"'
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    return str(value)


_INT_RANGES: dict[str, tuple[int, int]] = {
    "token_budget": (0, 10**9),
    "daemon_port": (1, 65535),
    "index_cache_ttl_seconds": (0, 10**9),
    "executor_timeout_seconds": (1, 10**6),
    "executor_max_tokens": (0, 10**9),
    "executor_retries": (0, 100),
    "output_preview_chars": (1, 10**8),
    "error_max_chars": (0, 10**8),
    "perf_cache_ttl_seconds": (0, 10**9),
    "perf_cache_max_rows": (0, 10**9),
    "adaptive_retries_min_samples": (1, 10**6),
    "adaptive_retries_min_queue_depth": (0, 10**6),
    "max_attempts": (1, 100),
    "max_history_tokens": (0, 10**9),
    "history_keep_turns": (0, 10**6),
    "judge_timeout_seconds": (1, 10**6),
    "judge_retries": (0, 100),
    "per_call_token_budget": (0, 10**9),
    "retention_days": (0, 36500),
    "daemon_max_concurrency": (1, 1000),
    "max_results": (1, 1000),
    "rerank_top_k": (1, 1000),
}
_FLOAT_RANGES: dict[str, tuple[float, float]] = {
    "pattern_match_weight": (0.0, 100.0),
    "name_in_prompt_boost": (0.0, 100.0),
    "cost_penalty_divisor": (0.000001, 10**9),
    "semantic_weight": (0.0, 1.0),
    "judge_escalation_threshold": (0.0, 1.0),
}
_LEGAL_POLICY_MODES = ("off", "warn", "enforce")
_ROOT_KEYS = {"schema_version", "core", "planner", "fallback_system_prompt"}
_TRUTHY_ENV = frozenset({"1", "true", "yes", "on"})


def strict_config_enabled() -> bool:
    """Whether AGENT_FOUNDRY_STRICT_CONFIG opts into fail-closed config loading."""
    return os.environ.get("AGENT_FOUNDRY_STRICT_CONFIG", "").strip().lower() in (_TRUTHY_ENV)


def _type_matches(value: Any, default: Any) -> bool:
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, int):
        return isinstance(value, int) and not isinstance(value, bool)
    if isinstance(default, float):
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if isinstance(default, str):
        return isinstance(value, str)
    if isinstance(default, list):
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    return True


def _validated_override(
    section: str, key: str, value: Any, default: Any, strict: bool
) -> tuple[bool, Any]:
    """Return (accepted, value). Strict mode raises; permissive keeps defaults."""

    def reject(message: str) -> tuple[bool, Any]:
        if strict:
            raise ValueError(f"{section}.{key}: {message}")
        print(f"WARN: {section}.{key}: {message}; keeping default.", file=sys.stderr)
        return False, default

    if not _type_matches(value, default):
        return reject(f"expected {type(default).__name__}, got {type(value).__name__}")
    if isinstance(default, float) and isinstance(value, int):
        value = float(value)
    if key in _INT_RANGES:
        low, high = _INT_RANGES[key]
        if not low <= value <= high:
            return reject(f"out of range [{low}, {high}]")
    if key in _FLOAT_RANGES:
        low, high = _FLOAT_RANGES[key]
        if not low <= value <= high:
            return reject(f"out of range [{low}, {high}]")
    if key == "policy_mode" and value not in _LEGAL_POLICY_MODES:
        return reject(f"expected one of {_LEGAL_POLICY_MODES}")
    return True, value


@dataclass(frozen=True)
class PlannerConfig:
    """Tunable planner weights. Frozen — construct a new instance to change."""

    pattern_match_weight: float = 0.3
    name_in_prompt_boost: float = 0.2
    cost_penalty_divisor: float = 5000.0
    max_results: int = 5
    semantic_enabled: bool = False
    semantic_model: str = "all-MiniLM-L6-v2"
    semantic_weight: float = 0.35
    rerank_enabled: bool = False
    rerank_top_k: int = 10


@dataclass(frozen=True)
class CoreConfig:
    """Runtime config. Frozen — construct a new instance to change."""

    skills_dir: str = "~/.config/agent-foundry/skills"
    index_path: str = "~/.config/agent-foundry/skills-index.json"
    default_llm: str = DEFAULT_MODEL
    fallback_llms: list[str] = field(default_factory=list)
    token_budget: int = 100000
    daemon_port: int = 8765
    daemon_trusted_hosts: list[str] = field(
        default_factory=lambda: ["localhost", "127.0.0.1", "::1"]
    )
    daemon_allow_remote: bool = False
    daemon_token_path: str = "~/.config/agent-foundry/daemon.token"
    index_cache_ttl_seconds: int = 60
    harness_type: str = "claude-code"
    executor_timeout_seconds: int = 120
    executor_max_tokens: int = 0
    executor_retries: int = 2
    attest_strict: bool = False
    attest_key_path: str = "~/.config/agent-foundry/attest.key"
    policy_mode: str = "warn"
    prompt_contract_enabled: bool = True
    strict_config: bool = False
    output_preview_chars: int = 8000
    error_max_chars: int = 1000
    perf_cache_enabled: bool = False
    perf_cache_ttl_seconds: int = 3600
    perf_cache_max_rows: int = 5000
    adaptive_retries: bool = False
    adaptive_retries_min_samples: int = 10
    adaptive_retries_min_queue_depth: int = 2
    max_attempts: int = 3
    max_history_tokens: int = 4000
    history_keep_turns: int = 4
    spill_enabled: bool = True
    spill_root: str = ""
    judge_timeout_seconds: int = 30
    judge_retries: int = 1
    judge_escalation_threshold: float = 0.75
    judge_escalation_model: str = ""
    per_call_token_budget: int = 0
    retention_days: int = 0
    daemon_max_concurrency: int = 8


@dataclass(frozen=True)
class Config:
    """Top-level config. Frozen; one instance per load.

    The runtime should treat the loaded Config as immutable. To change a value
    (e.g. after a `/plan --max N` call), construct a new Config with the change
    applied. Tests that want to override behavior should patch the fields they
    care about via dataclasses.replace.
    """

    core: CoreConfig = field(default_factory=CoreConfig)
    planner: PlannerConfig = field(default_factory=PlannerConfig)
    fallback_system_prompt: str | None = None
    config_path: Path = CONFIG_PATH
    schema_version: int = SCHEMA_VERSION

    @classmethod
    def load(cls, path: Path | None = None) -> Config:
        """Load config from path (default: ~/.config/agent-foundry/config.toml).

        Missing file or sections fall back to defaults. The returned Config
        is frozen; use `dataclasses.replace(cfg, core=...)` to derive a new
        instance with overrides (e.g. CLI flags).
        """
        p = Path(path) if path else CONFIG_PATH
        cfg = cls()
        strict_env = strict_config_enabled()
        if not p.exists():
            return dataclasses.replace(cfg, config_path=p)

        try:
            with open(p, "rb") as f:
                data = tomllib.load(f)
        except Exception as exc:
            message = f"failed to parse {p}: {exc}"
            if strict_env:
                # Fail closed: a malformed file cannot be partially trusted.
                raise ValueError(
                    f"{message} (AGENT_FOUNDRY_STRICT_CONFIG refuses to load)"
                ) from exc
            print(f"WARN: {message}; keeping defaults.", file=sys.stderr)
            return dataclasses.replace(cfg, config_path=p)

        strict = strict_env
        if isinstance(data.get("core"), dict) and data["core"].get("strict_config"):
            strict = True

        unknown_root = set(data) - _ROOT_KEYS
        if unknown_root:
            message = f"{p} has unknown top-level keys: {sorted(unknown_root)}"
            if strict:
                raise ValueError(message)
            print(f"WARN: {message} (ignored).", file=sys.stderr)

        on_disk_version = data.get("schema_version", SCHEMA_VERSION)
        if on_disk_version != SCHEMA_VERSION:
            message = f"{p} has schema_version={on_disk_version}, running version={SCHEMA_VERSION}."
            if strict:
                raise ValueError(message + " Refusing to load.")
            print(f"WARN: {message} Some keys may be ignored.", file=sys.stderr)

        core_data = data.get("core", {})
        planner_data = data.get("planner", {})
        for name, section in (("core", core_data), ("planner", planner_data)):
            if not isinstance(section, dict):
                message = f"{p} [{name}] must be a table"
                if strict:
                    raise ValueError(message)
                print(f"WARN: {message}; ignoring section.", file=sys.stderr)

        def collect(section_name: str, section: dict, defaults: Any) -> dict:
            if not isinstance(section, dict):
                return {}
            fields = defaults.__dataclass_fields__
            unknown = set(section) - set(fields)
            if unknown:
                message = f"{p} [{section_name}] has unknown keys: {sorted(unknown)}"
                if strict:
                    raise ValueError(message)
                print(f"WARN: {message} (ignored).", file=sys.stderr)
            accepted: dict[str, Any] = {}
            for key in fields:
                if key not in section:
                    continue
                ok, value = _validated_override(
                    section_name, key, section[key], getattr(defaults, key), strict
                )
                if ok:
                    accepted[key] = value
            return accepted

        core = dataclasses.replace(cfg.core, **collect("core", core_data, cfg.core))
        planner = dataclasses.replace(cfg.planner, **collect("planner", planner_data, cfg.planner))

        fallback_prompt = data.get("fallback_system_prompt")
        if fallback_prompt is not None and not isinstance(fallback_prompt, str):
            message = f"{p} fallback_system_prompt must be a string"
            if strict:
                raise ValueError(message)
            print(f"WARN: {message}; ignoring.", file=sys.stderr)
            fallback_prompt = None

        return dataclasses.replace(
            cfg,
            core=core,
            planner=planner,
            fallback_system_prompt=fallback_prompt,
            config_path=p,
        )

    def save(self, path: Path | None = None) -> Path:
        """Write current config to disk (overwrites)."""
        p = Path(path) if path else self.config_path
        p.parent.mkdir(parents=True, exist_ok=True)

        # Render manually (preserves section comments). Root keys must be
        # emitted before any [table] header or TOML binds them to that table.
        lines: list[str] = []
        lines.append("# Agent Foundry configuration")
        lines.append("# Generated by `agent-foundry init`. Edit to tune.")
        lines.append("")
        lines.append(f"schema_version = {SCHEMA_VERSION}")
        if self.fallback_system_prompt is not None:
            lines.append("# Optional override for the generic-reasoning fallback prompt.")
            lines.append(f"fallback_system_prompt = {_toml_value(self.fallback_system_prompt)}")
        else:
            lines.append("# Uncomment to override the fallback prompt:")
            lines.append('# fallback_system_prompt = "You are a helpful assistant..."')
        lines.append("")
        lines.append("[core]")
        for k, v in vars(self.core).items():
            lines.append(f"{k} = {_toml_value(v)}")
        lines.append("")
        lines.append("[planner]")
        for k, v in vars(self.planner).items():
            lines.append(f"{k} = {_toml_value(v)}")
        lines.append("")

        p.write_text("\n".join(lines), encoding="utf-8")
        return p


def init_config(force: bool = False) -> Config:
    """Create config dir + default config file. Returns loaded config."""
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not CONFIG_PATH.exists() or force:
        cfg = Config()
        cfg.save()
    return Config.load()
