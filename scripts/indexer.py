#!/usr/bin/env python3
"""Build `skills/index.json` from the shared catalog parser.

This is the build-time consumer of `agent_foundry.catalog`: parsing,
trigger derivation, and record normalization are shared with the runtime
indexer and the content lint. The CLI/output shape is unchanged for one
release; `sha256`, `author`, and `source` are additive fields.

Usage:
  ./scripts/indexer.py                # build skills/index.json
  ./scripts/indexer.py --validate     # also run JSON Schema validation
  ./scripts/indexer.py --pretty       # pretty-print output
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from agent_foundry.catalog import (
    build_manifest as catalog_build_manifest,
)
from agent_foundry.catalog import (
    iter_skill_paths,
    load_skill,
)

SKILLS_DIR = REPO_ROOT / "skills"
SCHEMAS_DIR = REPO_ROOT / "schemas"
OUTPUT_FILE = SKILLS_DIR / "index.json"
SCHEMA_FILE = SCHEMAS_DIR / "skill-manifest.schema.json"
VALID_CATEGORIES = {"core", "optional"}

__all__ = [
    "build_manifest",
    "build_output",
    "catalog_build_manifest",
    "validate_manifest",
]


def build_manifest(skill_md_path: Path) -> dict | None:
    """Build one manifest for the build-time index, or None when unusable."""
    try:
        entry = load_skill(skill_md_path, repo_root=REPO_ROOT)
    except OSError as exc:
        print(f"  ERROR reading {skill_md_path}: {exc}", file=sys.stderr)
        return None
    name = str(entry.frontmatter.get("name") or "").strip()
    description = str(entry.frontmatter.get("description") or "").strip()
    if not name or not description:
        try:
            shown = skill_md_path.relative_to(REPO_ROOT)
        except ValueError:
            shown = skill_md_path
        print(f"  SKIP (missing name/desc): {shown}", file=sys.stderr)
        return None
    return entry.manifest


def validate_manifest(manifest: dict) -> list[str]:
    """Return validation errors for a manifest built from the catalog."""
    errors = []
    if not re.match(r"^[a-z0-9-]+$", manifest.get("id", "")):
        errors.append(f"id {manifest.get('id')!r} must be lowercase-hyphenated")
    description = str(manifest.get("description", ""))
    if len(description) > 500:
        errors.append(f"description too long: {len(description)} chars (max 500)")
    if manifest.get("category") not in VALID_CATEGORIES:
        errors.append(f"category {manifest.get('category')!r} not in {VALID_CATEGORIES}")
    cost = manifest.get("estimated_token_cost", {})
    if not isinstance(cost.get("input"), int) or cost["input"] < 0:
        errors.append("estimated_token_cost.input invalid")
    if not isinstance(cost.get("output"), int) or cost["output"] < 0:
        errors.append("estimated_token_cost.output invalid")
    if (
        not isinstance(manifest.get("estimated_time_seconds"), int)
        or manifest["estimated_time_seconds"] < 0
    ):
        errors.append("estimated_time_seconds invalid")
    return errors


def build_output(manifests: list[dict]) -> dict:
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "schema_version": "1",
        "total_skills": len(manifests),
        "skills": manifests,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Agent-Foundry skill index")
    parser.add_argument(
        "--validate",
        action="store_true",
        help="Run JSON Schema validation against the output",
    )
    parser.add_argument("--pretty", action="store_true", help="Pretty-print the output JSON")
    args = parser.parse_args()

    if not SKILLS_DIR.exists():
        print(f"ERROR: {SKILLS_DIR} not found", file=sys.stderr)
        sys.exit(1)

    manifests: list[dict] = []
    errors: list[str] = []
    for skill_md in iter_skill_paths(SKILLS_DIR):
        if "/skills/skills/" in str(skill_md).replace("\\", "/"):
            continue
        manifest = build_manifest(skill_md)
        if manifest is None:
            continue
        for error in validate_manifest(manifest):
            errors.append(f"{manifest['id']}: {error}")
        manifests.append(manifest)

    if errors and not args.validate:
        print(f"\n{len(errors)} validation errors:", file=sys.stderr)
        for error in errors:
            print(f"  {error}", file=sys.stderr)

    if args.validate:
        try:
            import jsonschema
        except ImportError:
            print(
                "WARNING: jsonschema not installed, skipping schema validation. "
                "Run: pip install jsonschema",
                file=sys.stderr,
            )
        else:
            schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
            for manifest in manifests:
                try:
                    jsonschema.validate(manifest, schema)
                except jsonschema.ValidationError as exc:
                    errors.append(f"jsonschema: {manifest['id']}: {exc.message}")

    output = build_output(manifests)
    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    if args.pretty:
        OUTPUT_FILE.write_text(json.dumps(output, indent=2), encoding="utf-8")
    else:
        OUTPUT_FILE.write_text(json.dumps(output, separators=(",", ":")), encoding="utf-8")

    print(f"Indexed {len(manifests)} skills -> {OUTPUT_FILE.relative_to(REPO_ROOT)}")
    if errors and args.validate:
        print(f"  {len(errors)} schema errors (see above)", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
