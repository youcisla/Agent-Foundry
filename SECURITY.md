# Security policy

## Supported versions

The latest published release is supported. For the 0.6 line, security fixes
ship as a patch release.

## Reporting a vulnerability

Do not open a public issue for a suspected vulnerability.

Use GitHub's private vulnerability reporting:

https://github.com/youcisla/Agent-Foundry/security/advisories/new

Include:

- affected version or commit,
- a minimal reproduction,
- impact and attack preconditions,
- any known mitigations.

We will acknowledge the report, investigate, and coordinate disclosure. Do not
include live credentials, private keys, or private `docs/research/` content.

## Release and supply-chain controls

- npm and PyPI publishing use OIDC trusted publishing. No long-lived npm or
  PyPI token is stored in the repository.
- GitHub Actions are pinned to full commit SHAs.
- CI installs `pip-audit` from a hashed lock file.
- LiteLLM is pinned to a reviewed release. The 1.107.0 release was compromised
  on 2026-10-21; 1.106.2 is the safe version named in incident reporting.
- Release artifacts include `SHA256SUMS` over the wheel, the sdist and the skill
  archives; the MCP publisher download is pinned and checksum-verified.
- Each release attaches a CycloneDX SBOM generated offline from the shipped
  runtime closure (`python scripts/gen-sbom.py`). Dependency policy, review
  records and exception owners/expiry dates live in
  [docs/dependencies.md](docs/dependencies.md).
- `python scripts/check.py --release` gates the built artifacts, the SBOM and
  the dependency policy before a release.
- The npm package has no runtime dependencies and no install lifecycle scripts.
- Python packages are built in an isolated environment with pinned `build` and
  `twine` versions.

## If you installed a compromised dependency

Rotate npm tokens, PyPI tokens, GitHub PATs and OAuth sessions, SSH keys, cloud
keys, and any `.env` secrets. Check `.claude/`, `.vscode/`, and Python `.pth`
files for persistence. Uninstalling a package is not sufficient for every
known attack.

## Scope

This policy covers the Agent Foundry repository, the npm package
`@youcisla/agent-foundry`, the PyPI package `agent-foundry-runtime`, and the
MCP server `io.github.youcisla/agent-foundry`.
