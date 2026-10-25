"""Indexer: scan a skills tree, build the runtime `SkillIndex`.

Frontmatter parsing, trigger derivation, and record normalization live in
`agent_foundry.catalog`; this module keeps the runtime index behavior:
discovery order, duplicate handling, the virtual fallback skill, and the
mtime-based cache.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .catalog import (
    FRONTMATTER_RE,
    ID_RE,
    build_manifest,
    derive_triggers,
    estimate_cost_from_desc,
    estimate_time_from_name,
    iter_skill_paths,
    parse_frontmatter,
    summarize_description,
)
from .models import SkillIndex, SkillManifest

__all__ = [
    "FRONTMATTER_RE",
    "GENERIC_REASONING_ID",
    "GENERIC_REASONING_MANIFEST",
    "GENERIC_REASONING_SYSTEM_PROMPT",
    "ID_RE",
    "build_index",
    "build_manifest_from_frontmatter",
    "derive_triggers",
    "estimate_cost_from_desc",
    "estimate_time_from_name",
    "get_index_cached",
    "invalidate_cache",
    "parse_frontmatter",
    "read_index",
    "summarize_description",
    "write_index",
]

# Virtual fallback skill — injected by the indexer, not loaded from disk.
GENERIC_REASONING_ID = "generic-reasoning"
GENERIC_REASONING_SYSTEM_PROMPT = (
    "You are a helpful assistant. The user's prompt didn't match any specific "
    "skill. Respond thoughtfully and thoroughly."
)
GENERIC_REASONING_MANIFEST: dict[str, Any] = {
    "id": GENERIC_REASONING_ID,
    "name": "Generic Reasoning",
    "description": "Fallback skill for prompts that match no specific skill.",
    "trigger_patterns": [],
    "estimated_token_cost": {"input": 500, "output": 1500},
    "estimated_time_seconds": 5,
    "version": "0.1.0",
    "license": "MIT",
    "category": "core",
    "location": "__virtual__:generic-reasoning",
    "tags": ["fallback", "builtin"],
    "is_fallback": True,
}


def build_manifest_from_frontmatter(fm: dict, location: Path) -> dict:
    """Backward-compatible wrapper around `catalog.build_manifest`."""
    return build_manifest(fm, location)


def _record_stat(skill_stats: dict[str, list[int]], path: Path) -> None:
    try:
        stat = path.stat()
    except OSError:
        skill_stats[str(path)] = [-1, -1]
        return
    skill_stats[str(path)] = [int(stat.st_size), int(stat.st_mtime_ns)]


def build_index(skills_dir: Path, *, strict: bool = False) -> SkillIndex:
    """Walk `skills_dir` for SKILL.md files and return a SkillIndex.

    Duplicate IDs are never silently overwritten: lenient builds keep the
    first entry and record a warning; strict builds raise. Malformed skills
    are reported instead of disappearing without a trace. Every discovered
    SKILL.md is recorded in `skill_stats` (including malformed ones) so the
    cache can detect additions and deletions, not only edits.
    """
    skills: list[SkillManifest] = []
    skill_paths: dict[str, str] = {}
    skill_stats: dict[str, list[int]] = {}
    warnings: list[str] = []

    for path in iter_skill_paths(skills_dir):
        _record_stat(skill_stats, path)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            warnings.append(f"{path}: unreadable ({exc})")
            if strict:
                raise ValueError(warnings[-1]) from exc
            continue
        fm = parse_frontmatter(text)
        if not fm:
            warnings.append(f"{path}: no frontmatter")
            if strict:
                raise ValueError(warnings[-1])
            continue
        try:
            manifest = SkillManifest(**build_manifest(fm, path))
        except Exception as exc:
            warnings.append(f"{path}: invalid metadata ({exc})")
            if strict:
                raise ValueError(warnings[-1]) from exc
            continue
        if manifest.id in skill_paths:
            message = f"duplicate skill id {manifest.id!r}: {skill_paths[manifest.id]} and {path}"
            if strict:
                raise ValueError(message)
            warnings.append(message)
            continue
        skills.append(manifest)
        skill_paths[manifest.id] = str(path)

    fallback = SkillManifest(**GENERIC_REASONING_MANIFEST)
    skill_paths[fallback.id] = "__virtual__:" + GENERIC_REASONING_ID
    skills.append(fallback)

    try:
        root_mtime = int(skills_dir.stat().st_mtime_ns)
    except OSError:
        root_mtime = 0

    return SkillIndex(
        version="1",
        generated_at=datetime.now(timezone.utc),
        skills=skills,
        skill_paths=skill_paths,
        skill_stats=skill_stats,
        root=str(skills_dir),
        root_mtime_ns=root_mtime,
        warnings=warnings,
    )


def write_index(index: SkillIndex, out_path: Path) -> Path:
    """Write the index atomically as UTF-8 JSON."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.name + ".tmp")
    tmp.write_text(json.dumps(index.model_dump(mode="json"), indent=2), encoding="utf-8")
    os.replace(tmp, out_path)
    return out_path


def read_index(path: Path) -> SkillIndex | None:
    """Read the index from JSON. None if missing or invalid."""
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        return SkillIndex(**data)
    except Exception:
        return None


# ----- Module-level cache (TTL) -----

_CACHE: dict[str, tuple] = {}


def _current_skill_paths(root: Path) -> set[str]:
    try:
        return {str(path) for path in iter_skill_paths(root)}
    except OSError:
        return set()


def _stats_match(idx: SkillIndex) -> bool:
    """True when the cached index still describes the current skill tree.

    A new or removed SKILL.md anywhere under the root (including grouped
    nested layouts) invalidates the cache, as does an edited file. Older
    indexes without stats are always treated as stale.
    """
    if not idx.skill_stats or not idx.root:
        return False
    root = Path(idx.root)
    try:
        if int(root.stat().st_mtime_ns) != int(idx.root_mtime_ns):
            return False
    except OSError:
        return False
    discovered = _current_skill_paths(root)
    if discovered != set(idx.skill_stats):
        return False
    for path, expected in idx.skill_stats.items():
        try:
            stat = Path(path).stat()
        except OSError:
            return False
        if [int(stat.st_size), int(stat.st_mtime_ns)] != list(expected):
            return False
    return True


def get_index_cached(index_path: Path, ttl_seconds: int = 60) -> SkillIndex | None:
    """Return cached index if fresh; else reload and validate file stats."""
    key = str(index_path.resolve())
    now = time.time()
    if key in _CACHE:
        ts, idx = _CACHE[key]
        if now - ts < ttl_seconds and _stats_match(idx):
            return idx
        _CACHE.pop(key, None)

    idx = read_index(index_path)
    if idx is not None and _stats_match(idx):
        _CACHE[key] = (now, idx)
        return idx
    return None


def invalidate_cache(index_path: Path | None = None) -> None:
    if index_path is None:
        _CACHE.clear()
    else:
        _CACHE.pop(str(index_path.resolve()), None)
