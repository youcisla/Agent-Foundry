"""Single catalog parser for skill and agent Markdown documents.

Every consumer of `SKILL.md`/`AGENT.md` frontmatter imports this module:

* the runtime indexer (`agent_foundry.indexer`),
* the build-time indexer (`scripts/indexer.py`),
* the content lint (`scripts/foundry-lint.py`),
* the session index generator, once wired.

The parser is a deliberately small YAML subset: scalar keys, quoted or plain
multiline values, inline lists, block lists, and nested mappings. It never
raises on malformed input; callers validate the resulting mapping.
"""

from __future__ import annotations

import hashlib
import re
import textwrap
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

FRONTMATTER_RE = re.compile(r"\A---\n(.*?)\n---\n?(.*)\Z", re.DOTALL)
ID_RE = re.compile(r"^[a-z0-9-]+$")
KEBAB_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")

AUTHORED_STATUS = ("active", "draft", "deprecated")
RUNTIME_STATUS = ("active", "inactive", "deprecated")
SOURCE_VALUES = ("local", "bundled", "external")
CATEGORY_VALUES = ("core", "optional")

#: Authored status -> status accepted by `models.SkillManifest`.
_STATUS_ALIASES = {"draft": "inactive"}

# The trigger sentence must start a sentence: "Use when ...", "Apply on ...",
# "Use PROACTIVELY when ..." is also accepted. "Use whenever" is a when-form.
TRIGGER_SENTENCE_RE = re.compile(
    r"^(?:"
    r"(?:use|apply)"
    r"(?:\s+(?:proactively|this|it|only))?"
    r"\s+(?:when|whenever|on|for|before|after|during|at|while|until|to)"
    r")\b",
    re.IGNORECASE,
)
# Split a whole description into sentences without a variable-width lookbehind.
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_PIECE_SPLIT_RE = re.compile(r"\s*[,;]\s*|\s+or\s+", re.IGNORECASE)
_WORD_RE = re.compile(r"[a-z][a-z0-9-]{2,}")


# ---------------------------------------------------------------------------
# Frontmatter parsing
# ---------------------------------------------------------------------------


def _coerce(value: str) -> Any:
    """Unwrap quotes and parse inline YAML lists; otherwise return the string."""
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1]
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        return [_coerce(item) for item in inner.split(",") if item.strip()]
    return value


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _parse_block(lines: list[str], pos: int, indent: int) -> tuple[Any, int]:
    """Parse one indentation block into a dict or list; return (node, next_pos)."""
    if pos < len(lines) and lines[pos].strip().startswith("- "):
        items: list[Any] = []
        while pos < len(lines):
            line = lines[pos]
            if not line.strip():
                pos += 1
                continue
            if _indent(line) != indent or not line.strip().startswith("- "):
                break
            items.append(_coerce(line.strip()[2:].strip()))
            pos += 1
        return items, pos

    node: dict[str, Any] = {}
    while pos < len(lines):
        line = lines[pos]
        if not line.strip():
            pos += 1
            continue
        if _indent(line) != indent or line.strip().startswith("- "):
            break
        if ":" not in line:
            pos += 1
            continue
        key, _, raw_value = line.strip().partition(":")
        key = key.strip()
        raw_value = raw_value.strip()
        pos += 1
        if raw_value:
            # A plain or quoted multiline scalar: every deeper line continues
            # the value until the next key at this indentation.
            parts = [raw_value]
            while pos < len(lines):
                nxt = lines[pos]
                if not nxt.strip():
                    pos += 1
                    continue
                if _indent(nxt) <= indent:
                    break
                parts.append(nxt.strip())
                pos += 1
            node[key] = _coerce(" ".join(parts))
            continue
        # Empty value: nested block if the next meaningful line is deeper.
        probe = pos
        while probe < len(lines) and not lines[probe].strip():
            probe += 1
        if probe < len(lines) and _indent(lines[probe]) > indent:
            child, pos = _parse_block(lines, probe, _indent(lines[probe]))
            node[key] = child
        else:
            node[key] = ""
    return node, pos


def parse_frontmatter_block(raw: str) -> dict[str, Any]:
    """Parse the text between the two frontmatter fences."""
    normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in normalized.split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    if not lines:
        return {}
    node, _ = _parse_block(lines, 0, _indent(lines[0]))
    return node if isinstance(node, dict) else {}


def split_document(text: str) -> tuple[str | None, str]:
    """Return (frontmatter_block, body) or (None, text) when no frontmatter."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    match = FRONTMATTER_RE.match(normalized)
    if not match:
        return None, text
    return match.group(1), match.group(2)


def parse_document(text: str) -> tuple[dict[str, Any] | None, str]:
    """Return (frontmatter_mapping, body); mapping is None without a fence."""
    raw, body = split_document(text)
    if raw is None:
        return None, body
    return parse_frontmatter_block(raw), body


def parse_frontmatter(text: str) -> dict[str, Any] | None:
    """Return the frontmatter mapping, or None when the document has none."""
    return parse_document(text)[0]


# ---------------------------------------------------------------------------
# Trigger extraction
# ---------------------------------------------------------------------------


def trigger_clauses(description: str) -> list[str]:
    """Return every sentence-initial trigger clause in a description.

    Accepted markers: "Use when/on/for/before/after/at/during/while/until/to",
    "Use whenever", "Use PROACTIVELY when", "Apply when/on/for/...".
    One clause is the contract; callers count the result.
    """
    text = description or ""
    clauses: list[str] = []
    for raw_sentence in SENTENCE_SPLIT_RE.split(text):
        sentence = raw_sentence.strip().lstrip("\"'").strip()
        match = TRIGGER_SENTENCE_RE.match(sentence)
        if not match:
            continue
        clause = sentence[match.end() :].strip().rstrip(".").strip()
        if clause:
            clauses.append(clause)
    return clauses


def trigger_pieces(clause: str) -> list[str]:
    """Split one trigger clause into 3-80 character literal trigger pieces."""
    pieces: list[str] = []
    for raw in _PIECE_SPLIT_RE.split(clause or ""):
        piece = raw.strip().strip("\"'").rstrip(".").strip()
        if 3 < len(piece) < 80:
            pieces.append(piece)
    return pieces


def _description_fallback(description: str) -> str | None:
    words = _WORD_RE.findall((description or "").lower())[:3]
    if not words:
        return None
    return " ".join(words)


def derive_triggers(description: str) -> list[str]:
    """Return planner-ready regex triggers for a skill description.

    Uses the first trigger clause as literal pieces, plus one three-word
    fallback phrase from the description so a clause-less description still
    has a routing signal. Identical for every consumer.
    """
    desc = (description or "").strip().strip('"').strip("'")
    if not desc:
        return []
    triggers: list[str] = []
    clauses = trigger_clauses(desc)
    if clauses:
        for piece in trigger_pieces(clauses[0]):
            triggers.append(r"\b" + re.escape(piece.lower()))
    fallback = _description_fallback(desc)
    if fallback:
        triggers.append(r"\b" + r"\s+".join(re.escape(w) for w in fallback.split()))
    seen: set[str] = set()
    out: list[str] = []
    for trigger in triggers:
        if trigger not in seen and len(out) < 6:
            seen.add(trigger)
            out.append(trigger)
    return out


# ---------------------------------------------------------------------------
# Normalization and manifest construction
# ---------------------------------------------------------------------------


def _as_text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    if isinstance(value, (list, tuple)):
        return " ".join(str(item) for item in value)
    return str(value).strip()


def clean_description(description: Any) -> str:
    return _as_text(description).strip().strip('"').strip("'")


def derive_id(folder_name: str) -> str:
    """Derive a skill id from its directory name, sanitizing invalid chars."""
    name = (folder_name or "").strip().lower()
    if name and ID_RE.match(name):
        return name
    return re.sub(r"[^a-z0-9-]+", "-", name).strip("-") or "skill"


def derive_category(location: str | Path, declared: Any = None) -> str:
    """Return core/optional from the path, falling back to the declared value."""
    parts = [part.lower() for part in Path(str(location)).parts[:-2]]
    for candidate in CATEGORY_VALUES:
        if candidate in parts:
            return candidate
    declared_text = _as_text(declared).lower()
    return declared_text if declared_text in CATEGORY_VALUES else "core"


def normalize_status(status: Any) -> str:
    """Map an authored status to the runtime status enum."""
    text = _as_text(status).lower() or "active"
    if text in AUTHORED_STATUS:
        return _STATUS_ALIASES.get(text, text)
    return text


def normalize_source(source: Any) -> str:
    text = _as_text(source).lower() or "local"
    return text if text in SOURCE_VALUES else "local"


def estimate_cost_from_desc(name: str, description: str) -> dict[str, int]:
    """Heuristic cost estimate, kept byte-compatible with the old indexer."""
    lowered = (name or "").lower()
    if any(word in lowered for word in ("check", "audit", "verify", "review")):
        return {"input": 100, "output": 150}
    if any(word in lowered for word in ("design", "strategy", "decompose", "plan")):
        return {"input": 350, "output": 500}
    desc_len = len(description or "")
    return {
        "input": 200 + min(desc_len * 2, 400),
        "output": 300 + min(desc_len, 600),
    }


def estimate_time_from_name(name: str) -> int:
    lowered = (name or "").lower()
    if any(word in lowered for word in ("check", "verify", "audit")):
        return 2
    if any(word in lowered for word in ("design", "decompose", "strategy")):
        return 8
    return 3


def file_sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_manifest(
    fm: dict[str, Any],
    location: str | Path,
    *,
    repo_root: str | Path | None = None,
    text: str | None = None,
) -> dict[str, Any]:
    """Construct the one normalized record used by every consumer.

    `location` is the filesystem path to SKILL.md. The returned `location`
    is repo-relative when `repo_root` is given, absolute otherwise (the
    historical runtime behavior). Extra keys are ignored by
    `models.SkillManifest`, so the same dict can feed the pydantic model and
    the JSON index.
    """
    path = Path(location)
    name = _as_text(fm.get("name")) or path.parent.name
    description = clean_description(fm.get("description"))
    skill_id = derive_id(path.parent.name)
    category = derive_category(path, fm.get("category"))

    raw_cost = fm.get("estimated_token_cost")
    if isinstance(raw_cost, dict):
        cost = {
            "input": int(raw_cost.get("input", 200)),
            "output": int(raw_cost.get("output", 300)),
        }
    else:
        cost = estimate_cost_from_desc(name, description)

    raw_time = fm.get("estimated_time_seconds")
    try:
        if raw_time is None:
            raise TypeError("missing estimated_time_seconds")
        time_seconds = int(str(raw_time))
    except (TypeError, ValueError):
        time_seconds = estimate_time_from_name(name)

    trigger_patterns = fm.get("trigger_patterns")
    if isinstance(trigger_patterns, list) and trigger_patterns:
        triggers = [str(item) for item in trigger_patterns]
    else:
        triggers = derive_triggers(description)

    tags = fm.get("tags")
    if isinstance(tags, str):
        tags = [tags]
    elif not isinstance(tags, list):
        tags = []

    if repo_root is not None:
        try:
            location_label = str(path.resolve().relative_to(Path(repo_root).resolve()))
        except ValueError:
            location_label = str(path)
    else:
        location_label = str(path)
    location_label = location_label.replace("\\", "/")

    return {
        "id": skill_id,
        "name": name,
        "description": description,
        "version": str(fm.get("version", "0.1.0")),
        "license": str(fm.get("license", "MIT")),
        "author": str(fm.get("author", "Agent Foundry Contributors")),
        "category": category,
        "location": location_label,
        "execution_type": str(fm.get("execution_type") or "prompt"),
        "trigger_patterns": triggers,
        "estimated_token_cost": cost,
        "estimated_time_seconds": time_seconds,
        "dependencies": list(fm.get("dependencies") or []),
        "tags": [str(tag) for tag in tags],
        "is_fallback": False,
        "sha256": file_sha256(path),
        "source": normalize_source(fm.get("source")),
        "status": normalize_status(fm.get("status")),
        "contract_status": fm.get("contract_status") or None,
        "extracted_at": fm.get("extracted_at") or None,
    }


# ---------------------------------------------------------------------------
# Convenience loaders
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CatalogEntry:
    """One parsed skill/agent document plus its normalized manifest."""

    path: Path
    frontmatter: dict[str, Any]
    body: str
    manifest: dict[str, Any]


def iter_skill_paths(skills_dir: str | Path) -> Iterator[Path]:
    """Yield every SKILL.md under a skills root, sorted for determinism."""
    root = Path(skills_dir)
    if not root.exists():
        return
    yield from sorted(root.rglob("SKILL.md"))


def load_skill(path: str | Path, *, repo_root: str | Path | None = None) -> CatalogEntry:
    """Parse one SKILL.md into a normalized entry."""
    skill_path = Path(path)
    text = skill_path.read_text(encoding="utf-8")
    fm, body = parse_document(text)
    mapping = fm or {}
    manifest = build_manifest(mapping, skill_path, repo_root=repo_root, text=text)
    return CatalogEntry(
        path=skill_path,
        frontmatter=mapping,
        body=body,
        manifest=manifest,
    )


def iter_skills(
    skills_dir: str | Path, *, repo_root: str | Path | None = None
) -> Iterator[CatalogEntry]:
    for path in iter_skill_paths(skills_dir):
        yield load_skill(path, repo_root=repo_root)


def summarize_description(description: str, width: int = 80) -> str:
    """Return one compact, word-boundary-safe sentence for the session index."""
    text = " ".join((description or "").split())
    first = text.split(". ")[0].strip()
    if first and not first.endswith((".", "!", "?")):
        first += "."
    return textwrap.shorten(first, width=width, placeholder="…")
