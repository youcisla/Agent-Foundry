"""Config management: ~/.config/agent-foundry/config.toml."""
from __future__ import annotations

import dataclasses
import os
import sys
import tomllib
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
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    return str(value)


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
    def load(cls, path: Path | None = None) -> "Config":
        """Load config from path (default: ~/.config/agent-foundry/config.toml).

        Missing file or sections fall back to defaults. The returned Config
        is frozen; use `dataclasses.replace(cfg, core=...)` to derive a new
        instance with overrides (e.g. CLI flags).
        """
        p = Path(path) if path else CONFIG_PATH
        cfg = cls()
        if not p.exists():
            return dataclasses.replace(cfg, config_path=p)

        try:
            with open(p, "rb") as f:
                data = tomllib.load(f)
        except Exception as exc:
            print(f"WARN: failed to parse {p}: {exc}", file=sys.stderr)
            return dataclasses.replace(cfg, config_path=p)

        # Schema version check: warn on mismatch (older files load with defaults
        # applied; future bumps may refuse).
        on_disk_version = data.get("schema_version", 0)
        if on_disk_version and on_disk_version != SCHEMA_VERSION:
            print(
                f"WARN: {p} has schema_version={on_disk_version}, "
                f"running version={SCHEMA_VERSION}. Some keys may be ignored.",
                file=sys.stderr,
            )

        core_overrides = {
            k: data["core"][k]
            for k in cfg.core.__dataclass_fields__
            if k in data.get("core", {})
        }
        planner_overrides = {
            k: data["planner"][k]
            for k in cfg.planner.__dataclass_fields__
            if k in data.get("planner", {})
        }
        core = dataclasses.replace(cfg.core, **core_overrides)
        if core.policy_mode not in ("off", "warn", "enforce"):
            message = (
                f"{p} has policy_mode={core.policy_mode!r}; "
                "expected off, warn, or enforce."
            )
            if core.strict_config or os.environ.get("AGENT_FOUNDRY_STRICT_CONFIG") == "1":
                raise ValueError(message)
            print(f"WARN: {message} Falling back to warn.", file=sys.stderr)
            core = dataclasses.replace(core, policy_mode="warn")
        return dataclasses.replace(
            cfg,
            core=core,
            planner=dataclasses.replace(cfg.planner, **planner_overrides),
            fallback_system_prompt=data.get("fallback_system_prompt"),
            config_path=p,
        )

    def save(self, path: Path | None = None) -> Path:
        """Write current config to disk (overwrites)."""
        p = Path(path) if path else self.config_path
        p.parent.mkdir(parents=True, exist_ok=True)

        # Render manually (preserves section comments)
        lines: list[str] = []
        lines.append("# Agent Foundry configuration")
        lines.append("# Generated by `agent-foundry init`. Edit to tune.")
        lines.append("")
        lines.append(f"schema_version = {SCHEMA_VERSION}")
        lines.append("")
        lines.append("[core]")
        for k, v in vars(self.core).items():
            lines.append(f"{k} = {_toml_value(v)}")
        lines.append("")
        lines.append("[planner]")
        for k, v in vars(self.planner).items():
            lines.append(f"{k} = {_toml_value(v)}")
        lines.append("")
        if self.fallback_system_prompt is not None:
            # toml multiline
            lines.append("# Optional override for the generic-reasoning fallback prompt.")
            escaped = self.fallback_system_prompt.replace("\\", "\\\\").replace('"', '\\"')
            lines.append(f'fallback_system_prompt = "{escaped}"')
            lines.append("")
        else:
            lines.append("# Uncomment to override the fallback prompt:")
            lines.append('# fallback_system_prompt = "You are a helpful assistant..."')
            lines.append("")

        p.write_text("\n".join(lines))
        return p


def init_config(force: bool = False) -> Config:
    """Create config dir + default config file. Returns loaded config."""
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not CONFIG_PATH.exists() or force:
        cfg = Config()
        cfg.save()
    return Config.load()
