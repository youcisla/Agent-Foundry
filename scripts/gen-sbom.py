#!/usr/bin/env python3
"""Generate an offline CycloneDX SBOM for the shipped runtime closure.

The SBOM is built from the installed Python environment (`importlib.metadata`),
starting from the direct dependencies in `pyproject.toml` and walking their
declared requirements. No network access is used.

Usage:
    python scripts/gen-sbom.py                     # write dist/sbom/agent-foundry.cdx.json
    python scripts/gen-sbom.py --print             # stdout only
    python scripts/gen-sbom.py --out path.json
    python scripts/gen-sbom.py --check             # release gate: environment + policy docs

`--check` asserts that every direct dependency is installed, that the document
has the required CycloneDX fields, and that every direct dependency is named in
`docs/dependencies.md` (the review record). It does not compare against a
committed SBOM, because the SBOM is generated per release next to the artifacts.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "dist" / "sbom" / "agent-foundry.cdx.json"
POLICY_DOC = ROOT / "docs" / "dependencies.md"


def direct_dependencies() -> list[str]:
    """Names of the direct runtime dependencies parsed from pyproject.toml."""
    try:
        import tomllib
    except ModuleNotFoundError:  # pragma: no cover - 3.10 fallback
        import tomli as tomllib  # type: ignore[no-redef]

    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    names: list[str] = []
    for raw in data.get("project", {}).get("dependencies", []):
        name = raw
        for separator in (" ", "<", ">", "=", "!", "~", "[", ";"):
            name = name.split(separator, 1)[0]
        name = name.strip().lower()
        if not name or name in names:
            continue
        try:
            from packaging.requirements import Requirement

            marker = Requirement(raw).marker
            if marker is not None and not marker.evaluate({"extra": ""}):
                continue
        except Exception:
            pass
        names.append(name)
    return names


def _canonical(name: str) -> str:
    return name.strip().lower().replace("_", "-").replace(".", "-")


def _requirement_names(raw: str) -> list[str]:
    try:
        from packaging.requirements import Requirement
    except ModuleNotFoundError:  # pragma: no cover - packaging ships with pip/setuptools
        return []
    names: list[str] = []
    for line in (raw or "").splitlines():
        line = line.split(";", 1)[0].strip()
        if not line:
            continue
        try:
            requirement = Requirement(line)
        except Exception:
            continue
        if requirement.marker is not None and "extra" in str(requirement.marker):
            continue
        names.append(_canonical(requirement.name))
    return names


def installed() -> dict[str, metadata.Distribution]:
    found: dict[str, metadata.Distribution] = {}
    for distribution in metadata.distributions():
        name = distribution.metadata.get("Name")
        if name:
            found.setdefault(_canonical(name), distribution)
    return found


def runtime_closure(
    direct: list[str], dists: dict[str, metadata.Distribution]
) -> dict[str, metadata.Distribution]:
    """Direct dependencies plus their declared requirement closure."""
    closure: dict[str, metadata.Distribution] = {}
    queue = list(direct)
    while queue:
        name = queue.pop()
        if name in closure:
            continue
        distribution = dists.get(name)
        if distribution is None:
            continue
        closure[name] = distribution
        queue.extend(_requirement_names(distribution.metadata.get("Requires-Dist", "")))
    return closure


def component(name: str, distribution: metadata.Distribution) -> dict:
    version = distribution.version
    declared_license = distribution.metadata.get("License") or ""
    license_expression = ""
    for classifier in distribution.metadata.get_all("Classifier") or []:
        if classifier.startswith("License ::"):
            license_expression = classifier.split("::")[-1].strip()
            break
    return {
        "type": "library",
        "bom-ref": f"pkg:pypi/{name}@{version}",
        "name": name,
        "version": version,
        "purl": f"pkg:pypi/{name}@{version}",
        "scope": "required",
        "licenses": [
            {"license": {"name": license_expression or declared_license.strip() or "NOASSERTION"}}
        ],
        "supplier": {"name": distribution.metadata.get("Author") or "NOASSERTION"},
    }


def build_sbom() -> dict:
    direct = direct_dependencies()
    dists = installed()
    closure = runtime_closure(direct, dists)
    components = [component(name, closure[name]) for name in sorted(closure)]
    digest = uuid.uuid5(uuid.NAMESPACE_URL, "|".join(c["bom-ref"] for c in components)).hex
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{digest}",
        "version": 1,
        "metadata": {
            "tools": [{"name": "agent-foundry-gen-sbom", "version": "1"}],
            "component": {
                "type": "application",
                "bom-ref": "pkg:pypi/agent-foundry-runtime",
                "name": "agent-foundry-runtime",
                "version": package_version(),
            },
        },
        "components": components,
    }


def package_version() -> str:
    manifest = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    return manifest["version"]


def check(sbom: dict) -> list[str]:
    problems: list[str] = []
    direct = direct_dependencies()
    installed_names = installed()

    for name in direct:
        if name not in installed_names:
            problems.append(f"direct dependency not installed: {name}")
    if not sbom.get("components"):
        problems.append("SBOM has no components")

    policy = POLICY_DOC.read_text(encoding="utf-8").lower() if POLICY_DOC.exists() else ""
    if not policy:
        problems.append(f"missing policy document: {POLICY_DOC.relative_to(ROOT).as_posix()}")
    for name in direct:
        if name.lower() not in policy:
            problems.append(f"dependency policy does not review: {name}")

    for item in sbom.get("components", []):
        for field in ("name", "version", "purl", "bom-ref"):
            if not item.get(field):
                problems.append(f"component missing {field}: {item.get('name', '<unnamed>')}")
        if not item.get("licenses"):
            problems.append(f"component has no license entry: {item.get('name')}")
    if not sbom.get("metadata", {}).get("component", {}).get("version"):
        problems.append("SBOM application component has no version")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument(
        "--print",
        dest="print_only",
        action="store_true",
        help="write the document to stdout instead of a file",
    )
    parser.add_argument(
        "--check", action="store_true", help="validate the inventory and the dependency policy"
    )
    parser.add_argument("--json", action="store_true", help="machine-readable summary")
    args = parser.parse_args(argv)

    sbom = build_sbom()
    if args.check:
        problems = check(sbom)
        if args.json:
            print(json.dumps({"ok": not problems, "problems": problems}, indent=2))
        else:
            for problem in problems:
                print(f"FAIL {problem}")
            print(
                f"sbom check: {len(problems)} problem(s); "
                f"{len(sbom['components'])} components, "
                f"{len(direct_dependencies())} direct dependencies"
            )
        return 0 if not problems else 1

    text = json.dumps(sbom, indent=2, sort_keys=True) + "\n"
    if args.print_only:
        sys.stdout.write(text)
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")
    try:
        shown = args.out.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        shown = str(args.out)
    print(f"wrote {shown} ({len(sbom['components'])} components)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
