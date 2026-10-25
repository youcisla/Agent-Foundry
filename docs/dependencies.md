# Dependencies and supply chain

This document is the review record for every dependency the published artifacts
ship. The executable evidence is `python scripts/gen-sbom.py --check`, which
fails when a direct dependency is missing from this page or from the installed
environment. A release attaches the generated CycloneDX SBOM next to
`SHA256SUMS`.

Last verified: 2026-10-25 against `pyproject.toml`, `requirements-ci.txt`,
`requirements-release.txt` and `scripts/gen-sbom.py --check`.

## Policy

1. No new runtime dependency without an ADR entry and a review row below.
2. Runtime versions are ranges (or exact pins where a compromise was reported);
   build/release tooling is exact-pinned.
3. Advisory review: `pip-audit` runs in the `audit` CI job against the hashed
   `requirements-ci.txt`, and again in release `prepare`. Findings are
   revalidated against primary sources before a pin changes; the reviewer,
   reason and date go in this file.
4. An exception needs an owner and an expiry date. The checker does not parse
   this table yet; a maintainer confirms expiry at each release review.
5. **A pin is not proof of safety.** An exact pin or a hashed lock prevents
   silent substitution and drift; it does not prove the artifact is free of
   vulnerabilities or that the project is the only consumer.
6. The SBOM is generated offline from the installed environment, starting at
   the direct dependencies below and walking their declared requirements. It is
   a snapshot, not a promise that the resolved set stays fixed.

## Runtime dependencies (shipped in the wheel)

| Dependency | Constraint | Why it is here | Review / owner | Expiry |
|---|---|---|---|---|
| `pydantic` | `>=2.5` | Typed models for requests, skills and plans. | Reviewed 2026-10-25; owner: maintainers. Range keeps 3.10 support. | 2027-04-30 |
| `jsonschema` | `>=4.20,<5` | Standards-compliant validation for declared JSON Schema constraints. Added in Round 1; replaces a hand-rolled validator. | Reviewed 2026-10-25; owner: maintainers. <5 keeps the draft-2020-12 API stable. | 2027-04-30 |
| `click` | `>=8.1` | CLI command layer. | Reviewed 2026-10-25; owner: maintainers. | 2027-04-30 |
| `fastapi` | `>=0.110` | Local daemon HTTP API. | Reviewed 2026-10-25; owner: maintainers. | 2027-04-30 |
| `uvicorn[standard]` | `>=0.27` | ASGI server for the daemon. | Reviewed 2026-10-25; owner: maintainers. | 2027-04-30 |
| `httpx` | `>=0.27` | Client used by the CLI to talk to the daemon. | Reviewed 2026-10-25; owner: maintainers. | 2027-04-30 |
| `pyyaml` | `>=6.0` | Frontmatter parsing for skills and agents. | Reviewed 2026-10-25; owner: maintainers. | 2027-04-30 |
| `python-frontmatter` | `>=1.0` | Frontmatter parsing helper. | Reviewed 2026-10-25; owner: maintainers. | 2027-04-30 |
| `litellm` | `==1.106.2` | Provider abstraction. Exact pin: **1.107.0 was reported compromised on 2026-10-21** and 1.106.2 is the version named safe in the incident reporting. Do not widen without a new advisory review. | Reviewed 2026-10-25; owner: maintainers. | 2026-12-31 (re-review before widening) |
| `tomli` | `>=2.0; python_version < '3.11'` | TOML parsing on Python 3.10. Marker keeps it off newer interpreters. | Reviewed 2026-10-25; owner: maintainers. | 2027-04-30 |

## Optional extras

| Dependency | Constraint | Why it is optional | Review / owner | Expiry |
|---|---|---|---|---|
| `sentence-transformers` | `>=2.7` (`semantic` extra) | Semantic reranking. Pulls a large torch stack; disabled by default and never imported unless `semantic_enabled = true`. | Reviewed 2026-10-25; owner: maintainers. Installing it is a user decision. | 2027-04-30 |

## Build and release tooling (not shipped)

`requirements-release.txt` pins `build`, `twine`, `setuptools` and `wheel`
exactly; `requirements-ci.in` pins `pip-audit`, `ftfy` and `pytest` exactly and
`requirements-ci.txt` records their hashes. These are not installed for users;
they gate the artifact. The CI `audit` job installs the hashed lock with
`--require-hashes`, and release `prepare` repeats the audit.

## SBOM

```bash
python scripts/gen-sbom.py --check                   # policy + environment gate
python scripts/gen-sbom.py --print                   # CycloneDX 1.5 JSON on stdout
python scripts/gen-sbom.py --out dist/sbom/agent-foundry.cdx.json
```

The SBOM uses CycloneDX 1.5, deterministic `serialNumber` (UUIDv5 of the
component set), PyPI purls, licenses read from installed metadata, and the
application version from `package.json`. Release builds attach the generated
file to the GitHub Release with the skill ZIPs, wheel and sdist.

## Related

- [SECURITY.md](../SECURITY.md) — reporting a vulnerability.
- [LICENSES.md](../LICENSES.md) — shipped license inventory.
- [docs/testing.md](testing.md) — audit job and lock regeneration.
