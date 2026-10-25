#!/usr/bin/env python3
"""Content contract lint for Agent Foundry skills, agents and authoring docs.

This is the single content gate. It uses `agent_foundry.catalog` for
frontmatter parsing and trigger derivation, so the lint, the runtime indexer,
and the build-time indexer cannot disagree about what a skill says.

The lint is read-only. It never runs a generator, never calls a provider, and
never writes a file unless `--write-limits` is passed explicitly.

Usage:
  python scripts/foundry-lint.py                  # lint the whole catalog
  python scripts/foundry-lint.py --target skills/core/verify-first
  python scripts/foundry-lint.py --write-limits   # refresh docs/authoring.md block

Exit codes: 0 all checks pass, 1 one or more checks failed, 2 invalid arguments.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from agent_foundry import catalog

SKILLS_DIR = REPO_ROOT / "skills"
AGENTS_DIR = REPO_ROOT / "agents"
AUTHORING_DOC = REPO_ROOT / "docs" / "authoring.md"
HOOKS_DIR = REPO_ROOT / "hooks"
COMPACT_INDEX = HOOKS_DIR / "skill-index.txt"
FULL_INDEX = HOOKS_DIR / "skill-index-full.txt"
SESSION_START = HOOKS_DIR / "session-start.sh"

# Single source of truth for the documented limits. docs/authoring.md renders
# this table; tests assert the doc matches the constants in this module.
LIMITS = {
    "body_lines": 150,
    "body_bytes": 8 * 1024,
    "file_lines": 500,
    "description_min": 50,
    "description_max": 500,
    "checklist_min": 2,
    "example_reason_min": 15,
    "reference_min_bytes": 1024,
    "compact_index_tokens": 1000,
    "compact_summary_chars": 76,
}

REQUIRED_METADATA = (
    "name",
    "description",
    "version",
    "author",
    "license",
    "status",
    "source",
)
LICENSE_VALUES = frozenset({"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "CC-BY-4.0"})
STATUS_VALUES = frozenset({"active", "draft", "deprecated"})
SOURCE_VALUES = frozenset({"local", "bundled", "external"})
AGENT_MODELS = frozenset({"opus", "sonnet", "haiku", "inherit", ""})
BUILTIN_AGENT_NAMES = frozenset(
    {"default", "worker", "explorer", "general-purpose", "statusline-setup"}
)
TOOL_VOCAB = ("Read", "Grep", "Edit", "Write", "TodoWrite", "Task")
VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
KEBAB_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
PATH_REF = re.compile(r"(?<![\w./-])(?:\./)?((?:scripts|skills)/[A-Za-z0-9_./-]+\.(?:py|sh))")
MD_LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
REFERENCE_PATH = re.compile(r"references/[A-Za-z0-9_./-]+\.md")
YEAR_RE = re.compile(r"\b(20\d{2})\b")
PROCEDURE_HEADING = re.compile(r"^##\s+Procedure\s*$", re.IGNORECASE | re.MULTILINE)
ANTI_PATTERN_HEADING = re.compile(r"^##\s+Anti-patterns\s*$", re.IGNORECASE | re.MULTILINE)
ANTI_PATTERN_ANY = re.compile(r"^##\s+Anti-?patterns?\s*$", re.IGNORECASE | re.MULTILINE)
CHECKLIST_HEADING = re.compile(r"^##\s+Verification Checklist\s*$", re.IGNORECASE | re.MULTILINE)
CHECKLIST_ITEM = re.compile(r"^\s*[-*]\s+\[[ xX]\]\s+(.+)$", re.MULTILINE)
CHECKLIST_STEP = re.compile(r"\(step \d+\)")
NUMBERED_PROCEDURE_STEP = re.compile(r"^(?:###\s*\d+\b|\d+\.\s)", re.MULTILINE)
TRIGGER_HEADINGS = {
    "when to use": re.compile(r"^##\s+When to Use\s*$", re.IGNORECASE | re.MULTILINE),
    "auto-trigger": re.compile(r"^##\s+Auto-trigger\s*$", re.IGNORECASE | re.MULTILINE),
}
EXAMPLE_HEADING = re.compile(r"^##\s+(?:Worked [Ee]xample|Example|Before/after)\s*$", re.MULTILINE)
LIMITS_START = "<!-- lint-limits:start -->"
LIMITS_END = "<!-- lint-limits:end -->"
DUPLICATE_LINE_LIMIT = 0.15
FENCE = chr(96) * 3


@dataclass
class LintReport:
    errors: dict[str, list[str]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def add(self, path: str | Path, message: str) -> None:
        self.errors.setdefault(str(path), []).append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    @property
    def passed(self) -> int:
        return sum(1 for errors in self.errors.values() if not errors)

    @property
    def failed(self) -> int:
        return sum(1 for errors in self.errors.values() if errors)


# ---------------------------------------------------------------------------
# Skill checks. Each takes a catalog.CatalogEntry and returns error strings.
# ---------------------------------------------------------------------------


def check_metadata(entry: catalog.CatalogEntry) -> list[str]:
    fm = entry.frontmatter
    folder = entry.path.parent.name
    errors: list[str] = []
    for key in REQUIRED_METADATA:
        if not str(fm.get(key, "")).strip():
            errors.append(f"missing required metadata: {key}")
    name = str(fm.get("name", "")).strip()
    if name and not KEBAB_RE.match(name):
        errors.append(f"name must be lowercase kebab-case: {name!r}")
    if name and name != folder:
        errors.append(f"name {name!r} does not match folder {folder!r}")
    description = catalog.clean_description(fm.get("description"))
    if description:
        if len(description) < LIMITS["description_min"]:
            errors.append(
                f"description is {len(description)} chars (min {LIMITS['description_min']})"
            )
        if len(description) > LIMITS["description_max"]:
            errors.append(
                f"description is {len(description)} chars (max {LIMITS['description_max']})"
            )
    version = str(fm.get("version", "")).strip()
    if version and not VERSION_RE.match(version):
        errors.append(f"version must be semver: {version!r}")
    license_name = str(fm.get("license", "")).strip()
    if license_name and license_name not in LICENSE_VALUES:
        errors.append(f"license {license_name!r} not in {sorted(LICENSE_VALUES)}")
    status = str(fm.get("status", "")).strip()
    if status and status not in STATUS_VALUES:
        errors.append(f"status must be active|draft|deprecated (got {status!r})")
    source = str(fm.get("source", "")).strip()
    if source and source not in SOURCE_VALUES:
        errors.append(f"source must be local|bundled|external (got {source!r})")
    return errors


def check_trigger_clause(entry: catalog.CatalogEntry) -> list[str]:
    description = catalog.clean_description(entry.frontmatter.get("description"))
    clauses = catalog.trigger_clauses(description)
    if not clauses:
        return [
            "description has no parsable trigger clause "
            "(expected Use when/on/for/before/after/whenever or Apply ...)"
        ]
    if len(clauses) > 1:
        rendered = "; ".join(clause[:60] for clause in clauses)
        return [f"description has {len(clauses)} trigger clauses, expected exactly one: {rendered}"]
    return []


def check_body_limits(entry: catalog.CatalogEntry) -> list[str]:
    errors: list[str] = []
    body_lines = len(entry.body.splitlines())
    body_bytes = len(entry.body.encode("utf-8"))
    file_lines = len(entry.path.read_text(encoding="utf-8").splitlines())
    if body_lines > LIMITS["body_lines"]:
        errors.append(f"body is {body_lines} lines (house target max {LIMITS['body_lines']})")
    if body_bytes > LIMITS["body_bytes"]:
        errors.append(f"body is {body_bytes} bytes (max {LIMITS['body_bytes']} = 8 KB)")
    if file_lines > LIMITS["file_lines"]:
        errors.append(f"file is {file_lines} lines (hard ceiling {LIMITS['file_lines']})")
    return errors


def _section_text(body: str, heading_pattern: re.Pattern[str]) -> str | None:
    match = heading_pattern.search(body)
    if not match:
        return None
    tail = body[match.end() :]
    next_section = re.search(r"^##\s+", tail, re.MULTILINE)
    return tail[: next_section.start()] if next_section else tail


def check_structure(entry: catalog.CatalogEntry) -> list[str]:
    body = entry.body
    errors: list[str] = []
    procedures = PROCEDURE_HEADING.findall(body)
    if not procedures:
        errors.append("missing '## Procedure' section")
    elif len(procedures) > 1:
        errors.append("multiple '## Procedure' sections")
    anti_any = ANTI_PATTERN_ANY.findall(body)
    if not anti_any:
        errors.append("missing '## Anti-patterns' section")
    else:
        if not ANTI_PATTERN_HEADING.search(body):
            errors.append("anti-pattern section must be titled '## Anti-patterns'")
        section = _section_text(body, ANTI_PATTERN_ANY)
        bullets = re.findall(r"^\s*[-*]\s+.+", section or "", re.MULTILINE)
        if len(bullets) < 2:
            errors.append("anti-patterns section has fewer than 2 bullets")
    checklist_sections = CHECKLIST_HEADING.findall(body)
    if not checklist_sections:
        errors.append("missing '## Verification Checklist' section")
    elif len(checklist_sections) > 1:
        errors.append("multiple '## Verification Checklist' sections")
    else:
        section = _section_text(body, CHECKLIST_HEADING)
        items = re.findall(r"^\s*[-*]\s+\[[ xX]\]\s+.+", section or "", re.MULTILINE)
        if len(items) < LIMITS["checklist_min"]:
            errors.append(
                f"verification checklist has {len(items)} items (min {LIMITS['checklist_min']})"
            )
    trigger_hits = [name for name, pattern in TRIGGER_HEADINGS.items() if pattern.search(body)]
    if len(trigger_hits) > 1:
        errors.append("multiple trigger sections: " + ", ".join(sorted(trigger_hits)))
    return errors


def check_references(entry: catalog.CatalogEntry) -> list[str]:
    body = entry.body
    skill_dir = entry.path.parent
    reference_dir = skill_dir / "references"
    errors: list[str] = []
    body_links = [target.split("#")[0] for target in MD_LINK.findall(body)]
    for target in body_links:
        if not target or target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        if not (skill_dir / target).resolve().is_file():
            errors.append(f"broken relative link: {target}")
    attached = set()
    for match in REFERENCE_PATH.finditer(body.replace("\\", "/")):
        attached.add(match.group(0))
    reference_files: list[Path] = []
    if reference_dir.is_dir():
        reference_files = sorted(path for path in reference_dir.rglob("*.md") if path.is_file())
    for path in reference_files:
        rel = path.relative_to(skill_dir).as_posix()
        if rel not in attached:
            errors.append(f"orphan reference file (not linked from body): {rel}")
        elif (skill_dir / rel).resolve() != path.resolve():
            errors.append(f"reference link does not resolve: {rel}")
    return errors


def check_examples(entry: catalog.CatalogEntry) -> list[str]:
    fm = entry.frontmatter
    declared = str(fm.get("example", "")).strip().lower()
    if declared == "none":
        reason = str(fm.get("example_reason", "")).strip()
        if len(reason) < LIMITS["example_reason_min"]:
            return [
                "example: none requires an example_reason of at least "
                f"{LIMITS['example_reason_min']} chars"
            ]
        return []
    if declared and declared != "worked":
        return [f"example must be 'none' or 'worked' (got {declared!r})"]
    has_fence = "\n" + FENCE in entry.body
    has_heading = bool(EXAMPLE_HEADING.search(entry.body))
    if not (has_fence or has_heading):
        return [
            "no worked example found: add a fenced example or frontmatter "
            "'example: none' plus 'example_reason'"
        ]
    return []


def check_evidence_floor(entry: catalog.CatalogEntry) -> list[str]:
    """A mapped skill must tie every checklist item to a numbered procedure step."""
    declared = str(entry.frontmatter.get("evidence", "")).strip().lower()
    if declared not in ("", "mapped"):
        return [f"evidence must be 'mapped' when present (got {declared!r})"]
    if declared != "mapped":
        return []
    errors: list[str] = []
    checklist = _section_text(entry.body, CHECKLIST_HEADING) or ""
    items = CHECKLIST_ITEM.findall(checklist)
    missing = [item for item in items if not CHECKLIST_STEP.search(item)]
    if missing:
        errors.append(f"{len(missing)} of {len(items)} checklist items lack a '(step N)' map")
    procedure = _section_text(entry.body, PROCEDURE_HEADING) or ""
    steps = len(NUMBERED_PROCEDURE_STEP.findall(procedure))
    if steps < 2:
        errors.append("evidence: mapped requires at least two numbered procedure steps")
    return errors


def check_reference_substance(entry: catalog.CatalogEntry) -> list[str]:
    """Each linked reference must be substantive: >= 1 KB or >= 3 sections."""
    reference_dir = entry.path.parent / "references"
    if not reference_dir.is_dir():
        return []
    errors: list[str] = []
    for path in sorted(reference_dir.rglob("*.md")):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        sections = len(re.findall(r"^#{2,3}\s+", text, re.MULTILINE))
        if len(text.encode("utf-8")) < LIMITS["reference_min_bytes"] and sections < 3:
            errors.append(
                f"reference is too thin ({len(text.encode('utf-8'))} bytes, "
                f"{sections} sections): {path.relative_to(entry.path.parent).as_posix()}"
            )
    return errors


def check_tool_vocab(entry: catalog.CatalogEntry) -> list[str]:
    errors = []
    for term in TOOL_VOCAB:
        if re.search(rf"\b{term}\b", entry.body):
            errors.append(f'body mentions tool name "{term}" (use action verbs)')
    return errors


def check_paths(entry: catalog.CatalogEntry) -> list[str]:
    errors = []
    for ref in sorted(set(PATH_REF.findall(entry.body))):
        if not (REPO_ROOT / ref).exists():
            errors.append(f"referenced path does not exist: {ref}")
    return errors


def check_duplicate_ratio(entry: catalog.CatalogEntry) -> list[str]:
    lines = [line.strip() for line in entry.body.splitlines() if len(line.strip()) >= 20]
    if not lines:
        return []
    ratio = 1.0 - (len(set(lines)) / len(lines))
    if ratio > DUPLICATE_LINE_LIMIT:
        return [f"duplicate line ratio {ratio:.2f} exceeds {DUPLICATE_LINE_LIMIT:.2f}"]
    return []


def check_secrets(entry: catalog.CatalogEntry) -> list[str]:
    try:
        from agent_foundry.policy import scan_text
    except Exception as exc:  # the gate must explain a broken import
        return [f"secret scan unavailable: {exc}"]
    return [
        f"secret scan matched {decision.rule_id}"
        for decision in scan_text(entry.body, "outbound")
        if decision.decision == "deny"
    ]


SKILL_CHECKS = {
    "metadata": check_metadata,
    "trigger-clause": check_trigger_clause,
    "body-limits": check_body_limits,
    "structure": check_structure,
    "references": check_references,
    "examples": check_examples,
    "evidence-floor": check_evidence_floor,
    "reference-substance": check_reference_substance,
    "tool-vocab": check_tool_vocab,
    "paths": check_paths,
    "duplicate-ratio": check_duplicate_ratio,
    "secrets": check_secrets,
}


def lint_skill(path: Path, *, disabled: frozenset[str] = frozenset()) -> list[str]:
    entry = catalog.load_skill(path, repo_root=REPO_ROOT)
    errors: list[str] = []
    for name, check in SKILL_CHECKS.items():
        if name in disabled:
            continue
        errors.extend(check(entry))
    return errors


def stale_year_warnings(entry: catalog.CatalogEntry) -> list[str]:
    from datetime import datetime, timezone

    current = datetime.now(timezone.utc).year
    years = sorted({int(year) for year in YEAR_RE.findall(entry.body)})
    return [
        f"{entry.path}: year literal {year} looks stale" for year in years if year < current - 1
    ]


# ---------------------------------------------------------------------------
# Agent checks
# ---------------------------------------------------------------------------


def check_agent(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    fm, body = catalog.parse_document(text)
    fm = fm or {}
    errors: list[str] = []
    name = str(fm.get("name", "")).strip()
    folder = path.parent.name
    for key in REQUIRED_METADATA:
        if not str(fm.get(key, "")).strip():
            errors.append(f"missing required metadata: {key}")
    if not name.startswith("af-"):
        errors.append(f"agent name must start with 'af-' (got {name!r})")
    if name.replace("af-", "", 1) in BUILTIN_AGENT_NAMES:
        errors.append(f"agent name {name!r} collides with a built-in name")
    if name and name != folder:
        errors.append(f"agent name {name!r} does not match folder {folder!r}")
    description = catalog.clean_description(fm.get("description"))
    if description and not (
        LIMITS["description_min"] <= len(description) <= LIMITS["description_max"]
    ):
        errors.append(
            f"agent description is {len(description)} chars "
            f"(expected {LIMITS['description_min']}-{LIMITS['description_max']})"
        )
    version = str(fm.get("version", "")).strip()
    if version and not VERSION_RE.match(version):
        errors.append(f"agent version must be semver: {version!r}")
    license_name = str(fm.get("license", "")).strip()
    if license_name and license_name not in LICENSE_VALUES:
        errors.append(f"agent license {license_name!r} not in allowed set")
    status = str(fm.get("status", "")).strip()
    if status and status not in STATUS_VALUES:
        errors.append(f"agent status invalid: {status!r}")
    source = str(fm.get("source", "")).strip()
    if source and source not in SOURCE_VALUES:
        errors.append(f"agent source invalid: {source!r}")
    model = str(fm.get("model", "")).lower()
    if model and model not in AGENT_MODELS:
        errors.append(f"model must be opus|sonnet|haiku|inherit (got {model!r})")
    tools = fm.get("tools", [])
    if isinstance(tools, list):
        for tool in tools:
            if not re.match(r"^[a-z][a-z0-9_]*$", str(tool)):
                errors.append(f"invalid tool allowlist entry: {tool!r}")
        if len(set(map(str, tools))) != len(tools):
            errors.append("tool allowlist has duplicates")
    else:
        errors.append("tools must be an inline list, for example tools: []")
    if len(body.strip()) < 100:
        errors.append("agent body is < 100 chars (probably empty)")
    return errors


# ---------------------------------------------------------------------------
# Catalog-level and docs checks
# ---------------------------------------------------------------------------


def check_catalog(report: LintReport, skills: list[Path], agents: list[Path]) -> None:
    seen: dict[str, str] = {}
    for path in skills:
        fm, _ = catalog.parse_document(path.read_text(encoding="utf-8"))
        name = str((fm or {}).get("name", "")).strip()
        if not name:
            continue
        if name in seen and seen[name] != str(path):
            report.add(path, f"duplicate skill name {name!r} (also in {seen[name]})")
        else:
            seen[name] = str(path)
    agent_names: set[str] = set()
    for path in agents:
        fm, _ = catalog.parse_document(path.read_text(encoding="utf-8"))
        name = str((fm or {}).get("name", "")).strip()
        if name and name in agent_names:
            report.add(path, f"duplicate agent name {name!r}")
        agent_names.add(name)


def docs_limits_block() -> str:
    rows = [
        (
            "body lines",
            f"<= {LIMITS['body_lines']} (house target; move depth to references/)",
        ),
        ("body bytes", f"<= {LIMITS['body_bytes']} (8 KB)"),
        ("whole file lines", f"<= {LIMITS['file_lines']} (hard ceiling)"),
        (
            "description",
            f"{LIMITS['description_min']}-{LIMITS['description_max']} chars, "
            "exactly one parsable trigger clause",
        ),
        ("verification checklist", f">= {LIMITS['checklist_min']} checkbox items"),
        (
            "references",
            "every references/*.md linked from SKILL.md and every relative link resolves",
        ),
        (
            "example evidence",
            "a fenced worked example, or frontmatter 'example: none' with "
            f"'example_reason' >= {LIMITS['example_reason_min']} chars",
        ),
        (
            "evidence mapping",
            "frontmatter 'evidence: mapped' requires every checklist item to carry "
            "'(step N)' and at least two numbered procedure steps",
        ),
        (
            "reference substance",
            "each references/*.md is >= 1 KB or has >= 3 sections",
        ),
        (
            "startup index",
            f"compact SessionStart index <= {LIMITS['compact_index_tokens']} tokens "
            f"(currently well under); per-summary <= {LIMITS['compact_summary_chars']} chars; "
            "full index text parity checked",
        ),
    ]
    lines = [
        LIMITS_START,
        "| Limit | Value |",
        "|---|---|",
    ]
    lines.extend(f"| {label} | {value} |" for label, value in rows)
    lines.append(LIMITS_END)
    return "\n".join(lines)


def check_hook_indexes(skills: list[Path]) -> list[str]:
    """Enforce the startup context budget and full-index text parity."""
    errors: list[str] = []
    if not SESSION_START.is_file():
        errors.append("hooks/session-start.sh is missing")
    else:
        script = SESSION_START.read_text(encoding="utf-8")
        if "1%" in script or "even a 1" in script:
            errors.append(
                "session-start.sh still uses the '1% chance' loading bias; "
                "use routing-first guidance"
            )
        if "skill-index.txt" not in script:
            errors.append("session-start.sh does not read hooks/skill-index.txt")
    expected: list[tuple[str, str]] = []
    for path in sorted(skills):
        fm, _ = catalog.parse_document(path.read_text(encoding="utf-8"))
        description = " ".join(str((fm or {}).get("description") or "").split())
        expected.append((path.parent.name, description))
    if not COMPACT_INDEX.is_file():
        return [*errors, "hooks/skill-index.txt is missing"]
    compact_text = COMPACT_INDEX.read_text(encoding="utf-8")
    tokens = (len(compact_text.encode("utf-8")) + 3) // 4
    if tokens > LIMITS["compact_index_tokens"]:
        errors.append(f"compact index is ~{tokens} tokens (max {LIMITS['compact_index_tokens']})")
    compact_lines = [line for line in compact_text.splitlines() if line.strip()]
    if len(compact_lines) != len(expected):
        errors.append(f"compact index has {len(compact_lines)} lines, expected {len(expected)}")
    for line in compact_lines:
        if not line.startswith("- ") or ": " not in line:
            errors.append(f"malformed compact index line: {line[:60]!r}")
            continue
        name, summary = line[2:].split(": ", 1)
        if len(summary) > LIMITS["compact_summary_chars"]:
            errors.append(
                f"compact summary for {name} is {len(summary)} chars "
                f"(max {LIMITS['compact_summary_chars']})"
            )
    compact_names = [line[2:].split(": ", 1)[0] for line in compact_lines if line.startswith("- ")]
    expected_names = [name for name, _ in expected]
    if compact_names != expected_names:
        errors.append("compact index skill order/names differ from the skills tree")
    if not FULL_INDEX.is_file():
        errors.append("hooks/skill-index-full.txt is missing (run gen-skill-index.py --full)")
        return errors
    full_lines = [
        line for line in FULL_INDEX.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    if len(full_lines) != len(expected):
        errors.append(f"full index has {len(full_lines)} lines, expected {len(expected)}")
    for line, (name, description) in zip(full_lines, expected, strict=False):
        if not line.startswith("- ") or ": " not in line:
            errors.append(f"malformed full index line: {line[:60]!r}")
            continue
        line_name, line_description = line[2:].split(": ", 1)
        if line_name != name:
            errors.append(f"full index order differs at {line_name!r}, expected {name!r}")
        elif line_description != description:
            errors.append(f"full index description for {name} is stale")
    return errors


def check_authoring_docs() -> list[str]:
    if not AUTHORING_DOC.is_file():
        return [f"missing authoring doc: {AUTHORING_DOC.relative_to(REPO_ROOT)}"]
    text = AUTHORING_DOC.read_text(encoding="utf-8")
    if LIMITS_START not in text or LIMITS_END not in text:
        return [
            "docs/authoring.md is missing the generated limits block; run "
            "python scripts/foundry-lint.py --write-limits"
        ]
    start = text.index(LIMITS_START)
    end = text.index(LIMITS_END, start) + len(LIMITS_END)
    if text[start:end].strip() != docs_limits_block():
        return [
            "docs/authoring.md limits block is stale; run "
            "python scripts/foundry-lint.py --write-limits"
        ]
    return []


def write_authoring_limits() -> None:
    text = AUTHORING_DOC.read_text(encoding="utf-8")
    block = docs_limits_block()
    if LIMITS_START in text and LIMITS_END in text:
        start = text.index(LIMITS_START)
        end = text.index(LIMITS_END, start) + len(LIMITS_END)
        text = text[:start] + block + text[end:]
    else:
        text = text.rstrip() + "\n\n## Enforced limits\n\n" + block + "\n"
    AUTHORING_DOC.write_text(text, encoding="utf-8")


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def iter_targets(target: Path | None) -> tuple[list[Path], list[Path]]:
    if target is not None:
        if target.is_dir():
            skill = target / "SKILL.md"
            agent = target / "AGENT.md"
            return (
                [skill] if skill.is_file() else [],
                [agent] if agent.is_file() else [],
            )
        if target.name == "AGENT.md":
            return [], [target]
        return [target], []
    return (
        sorted(SKILLS_DIR.rglob("SKILL.md")) if SKILLS_DIR.is_dir() else [],
        sorted(AGENTS_DIR.rglob("AGENT.md")) if AGENTS_DIR.is_dir() else [],
    )


def run(
    target: Path | None = None,
    *,
    allow_tool_vocab: bool = False,
    disabled: frozenset[str] = frozenset(),
) -> LintReport:
    report = LintReport()
    skills, agents = iter_targets(target)
    if target is not None and not skills and not agents:
        report.add(str(target), "target matched no SKILL.md or AGENT.md")
        return report
    disabled_checks = disabled | ({"tool-vocab"} if allow_tool_vocab else frozenset())
    for path in skills:
        errors = lint_skill(path, disabled=disabled_checks)
        entry = catalog.load_skill(path, repo_root=REPO_ROOT)
        report.errors.setdefault(str(path), []).extend(errors)
        for warning in stale_year_warnings(entry):
            report.warn(warning)
    for path in agents:
        report.errors.setdefault(str(path), []).extend(check_agent(path))
    if target is None:
        check_catalog(report, skills, agents)
        report.errors.setdefault(str(AUTHORING_DOC), []).extend(check_authoring_docs())
        report.errors.setdefault(str(COMPACT_INDEX), []).extend(check_hook_indexes(skills))
    return report


def main(argv: list[str] | None = None, *, program: str = "foundry-lint") -> int:
    parser = argparse.ArgumentParser(
        description="Content contract lint for Agent Foundry skills and agents"
    )
    parser.add_argument(
        "--allow-tool-vocab",
        action="store_true",
        help="skip the tool-name vocabulary check (transition compatibility)",
    )
    parser.add_argument(
        "--target",
        default=None,
        help="specific SKILL.md, AGENT.md, or containing folder",
    )
    parser.add_argument(
        "--write-limits",
        action="store_true",
        help="refresh the generated limits block in docs/authoring.md",
    )
    parser.add_argument(
        "--list-checks",
        action="store_true",
        help="list the checks and exit",
    )
    args = parser.parse_args(argv)

    if args.list_checks:
        for name in SKILL_CHECKS:
            print(name)
        return 0
    if args.write_limits:
        write_authoring_limits()
        print(f"wrote limits block to {AUTHORING_DOC.relative_to(REPO_ROOT)}")
        return 0

    target = Path(args.target).resolve() if args.target else None
    if target is not None and not target.exists():
        print(f"{program}: target does not exist: {args.target}", file=sys.stderr)
        return 2
    report = run(target, allow_tool_vocab=args.allow_tool_vocab)
    print(f"{program} (static): {report.passed} passed, {report.failed} failed")
    for path, errors in report.errors.items():
        if not errors:
            continue
        print(f"\n{path}:")
        for error in errors:
            print(f"  - {error}")
    for warning in report.warnings:
        print(f"WARN {warning}")
    return 0 if report.failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
