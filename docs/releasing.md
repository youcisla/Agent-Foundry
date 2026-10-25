# Releasing Agent Foundry

This is the maintainer runbook for versioning, tagging, and publishing. The
release workflow is the only supported publish path. The local
`scripts/publish.sh` is an emergency fallback, not the default.

Last verified: 2026-10-25 against `scripts/check.py`, `scripts/check_artifacts.py`,
`scripts/package-release.py` and `.github/workflows/release.yml`.

## Release model

- `package.json` is the single version source.
- `python scripts/sync-version.py` copies that version into every surfaced file.
- `python scripts/sync-version.py --check` is a release gate.
- A release is an annotated `vMAJOR.MINOR.PATCH` tag plus a GitHub Release.
- Tags and releases are created by `.github/workflows/release.yml`.
- Publishing happens in the same workflow run that creates the tag. A tag
  pushed with the workflow `GITHUB_TOKEN` does not trigger another workflow, so
  splitting creation and publishing would create a tag with no publish.
- There is no publish on every push to `main`.
- The CI matrix does not run on tag pushes (`tags-ignore: v*`), so a tag starts
  only `release.yml`; run `python scripts/check.py --all` before tagging.

## Prerequisites

Complete these once, before the first real release.

### 1. PyPI trusted publisher

The existing PyPI trusted publisher is registered for workflow
`publish-pypi.yml` and environment `pypi`. Change it to:

- Owner: `youcisla`
- Repository: `Agent-Foundry`
- Workflow: `release.yml`
- Environment: `pypi`

If the old workflow is deleted before this change, PyPI publishing fails with
an OIDC claim mismatch.

### 2. npm trusted publisher

Register a trusted publisher for the public npm package
`@youcisla/agent-foundry`:

- Repository: `youcisla/Agent-Foundry`
- Workflow: `release.yml`
- Environment: leave empty unless a `release` environment is configured and
  the npm publisher entry names it.

Do not create an `NPM_TOKEN` secret. The workflow uses OIDC. GitHub Packages is
a separate target and uses the workflow-scoped `GITHUB_TOKEN`.

### 3. GitHub Packages

The package is already published at:

`https://github.com/youcisla/Agent-Foundry/pkgs/npm/agent-foundry`

The `npm-github` job needs `packages: write`. Confirm the package settings
allow the repository workflow to publish. This job does not use a personal npm
token.

### 4. Environments and approvals

Create or confirm:

- `pypi`: required reviewers enabled.
- `release`: optional, but recommended if npm is configured to require it.

A tag push by a collaborator must not publish without human approval.

### 5. Branch and tag rules

Protect `main`:

- Require a pull request before merging.
- Require the CI checks.
- Block force pushes.
- Block deletion.
- Allow the release identity to push the version commit, or switch to a
  version pull request if branch protection does not allow a bypass.

Protect `v*` tags:

- Restrict creation to the release workflow or maintainers.
- Block updates and deletion.

### 6. No long-lived registry tokens

Required repository secrets: none for npm or PyPI. `GITHUB_TOKEN` is provided
by Actions. If a workflow asks for `NPM_TOKEN`, the workflow is wrong.

## Version policy

- Patch: fixes, documentation, security pins that do not change the public API.
- Minor: new skills, new commands, new optional behavior.
- Major: removed commands, changed configuration keys, incompatible schema.
- The project is pre-1.0. A minor release may still contain a breaking change;
  call it out explicitly in `CHANGELOG.md`.
- Do not hand-edit version strings outside `package.json`. Run
  `python scripts/sync-version.py` after every bump.

## Dry run

Run this after the workflow is merged and before the first real release:

```bash
gh workflow run release.yml \
  -f bump=none \
  -f dry_run=true
```

The dry run must:

- run every gate through the single entry point (`python scripts/check.py --all`),
- build the Python sdist and wheel and run `twine check`,
- run `npm pack --dry-run` and `npm publish --dry-run`,
- run `python scripts/check-package.py --require-npm` and fail the build on a
  payload violation,
- create no commit, tag, registry version, or GitHub Release.

Inspect the run log. The npm package is an **installer distribution**: it must
contain the installer entry point and wrappers, `skills/`, `agents/`, the
adapter assets the installer reads (`.claude-plugin`, `.codex`, `.cursor`,
`.gemini`, `.opencode`, `.antigravity`, `.codebuddy`, `.joycode`),
`AGENTS.md`, `docs/harness-compatibility.md`, and the legal/user files. It must
**not** contain `agent_foundry/` Python sources, `skills/index.json`, the
maintainer `hooks/` directory, or any `__pycache__`/`.pyc` artifact. The
contract, including the file-count and byte budget, lives in
`scripts/check-package.py`; a violation is a release blocker, not a warning.
The wheel and sdist are built from `agent_foundry/` only; their expected
contents are asserted by the packaging gate, not by hand inspection.

## Emergency local publish

The workflow above is the only supported release path. As a last resort,
`scripts/publish.sh` can publish locally, in two explicit phases:

```bash
bash scripts/publish.sh                     # gates + npm dry-run only
bash scripts/publish.sh --publish           # bump, commit, publish, tag, push
bash scripts/publish.sh --publish --no-bump # publish the current version
```

The default (or `--dry-run`) runs `python scripts/check.py --all` plus
`python scripts/check_artifacts.py` and `npm publish --dry-run`, but creates no
version bump, commit, tag, index change, or remote write. `--publish` is
required for any mutation. It refuses a dirty tree, stages only the known
version surfaces (never `git add -u`), and stops on the first failed gate.
It then creates the tag locally before publishing and pushes the tag only after
a successful npm publish; if the push or a later channel fails, it prints an
explicit npm-only recovery banner. PyPI, GitHub Packages, the MCP registry and
the GitHub Release are completed by the tag-triggered `release.yml` run.

## Real release

The version comes from `package.json`; never restate it here. A release with
`bump=none` publishes the version already committed there (`0.6.0` at the time
of writing).

```bash
gh workflow run release.yml \
  -f bump=none \
  -f dry_run=false
```

For a version already set in `package.json`, use `bump=none`. The workflow
creates the tag at `HEAD` only if it does not already exist. If the tag exists
at a different commit, the workflow fails before publishing.

The workflow performs these jobs in order:

1. `prepare`: verify or create the version, run `python scripts/check.py --all`
   plus the hashed audit, commit the version surfaces, create and push the tag.
2. `npm`: publish to public npm with trusted publishing and provenance.
3. `npm-github`: publish to GitHub Packages with `GITHUB_TOKEN`.
4. `pypi`: build, check, and publish to PyPI with attestations.
5. `mcp`: publish `server.json` to the MCP Registry after PyPI succeeds.
6. `github-release`: build the wheel and sdist with the pinned backend
   (`python -m build --no-isolation`), build the skill/agent archives from the
   tag, write `SHA256SUMS` over every artifact, and create the GitHub Release.

Public npm and GitHub Packages may run in parallel. PyPI may run in parallel.
MCP waits for PyPI. The GitHub Release waits for all package registries.

## Release assets

The GitHub Release carries:

- the wheel and sdist built from the tag by the pinned backend;
- `agent-foundry-core-skills.zip` (31 skills, each at `<skill>/SKILL.md`)
- `agent-foundry-optional-skills.zip` (10 skills)
- `agent-foundry-agents.zip` (3 agents)
- `SHA256SUMS`, covering the wheel, the sdist and the three archives

`scripts/package-release.py` writes the ZIPs with fixed entry metadata derived
from the commit time, so two builds of the same revision produce identical
bytes and identical `SHA256SUMS`. The archives contain only tracked skill,
agent, and license files. They must not contain `docs/research/`, `plans/`,
local paths, or generated caches. `python scripts/check_artifacts.py` is the
separate gate for the Python artifacts themselves (build, twine check, wheel
manifest, install).

There is no committed `uv.lock`: the enforced lock is
`requirements-ci.txt`, installed with `--require-hashes` in the `audit` job.
A local `uv.lock` is ignored and must never be attached to a release.

## Recovery

| Failure point | What exists | Recovery |
|---|---|---|
| `prepare` fails | Nothing published | Fix the cause and rerun |
| `npm` fails | Tag exists, PyPI maybe pending | Rerun with `bump=none`, `dry_run=false` |
| `npm-github` fails | Public npm and PyPI may exist | Rerun the failed job; the other jobs skip existing versions |
| `pypi` fails | npm may exist | Rerun with `bump=none`; npm skips the existing version |
| `mcp` fails | npm and PyPI exist | Rerun the MCP job, or rerun with `bump=none` and let the registries skip |
| `github-release` fails | All registries exist | Rerun the release job; `gh release view` prevents duplicates |

Do not delete and recreate a published version. Registries treat that as a
supply-chain event. Publish a new patch instead.

## Verification

```bash
npm view @youcisla/agent-foundry version
curl -fsSL https://pypi.org/pypi/agent-foundry-runtime/json | jq -r .info.version
gh release view "v$VERSION"
```

Also check:

- GitHub Packages package version.
- MCP Registry entry `io.github.youcisla/agent-foundry`.
- npm provenance on the package page.
- PyPI attestations on the project page.
- `SHA256SUMS` matches the downloaded release assets.
- `npm audit signatures` passes in a clean directory.
- `pip-audit` passes in a clean environment.

## Security checklist

Recent compromises in npm, PyPI, and Packagist mean a green publish is not
enough. Before and after a release:

- Confirm `pyproject.toml` pins `litellm==1.106.2` or a later reviewed version.
  LiteLLM 1.107.0 was compromised on 2026-10-21.
- Run `pip-audit` and review the result. CI installs it from the hashed
  `requirements-ci.txt`; update that lock deliberately, do not use `latest`.
- Confirm no workflow uses a floating action tag.
- Confirm no workflow references `NPM_TOKEN` or a PyPI token.
- Confirm the MCP publisher download is pinned and its SHA-256 is verified
  against the checksum committed in the workflow.
- Confirm the release assets have `SHA256SUMS`.
- If any contributor installed a compromised package, rotate npm tokens, PyPI
  tokens, GitHub PATs, SSH keys, cloud keys, and any `.env` secrets. Check
  `.claude/` and `.vscode/` for injected hooks. Uninstalling the package is not
  enough; some attacks install `.pth` or editor persistence.

## Branch cleanup

Current branches:

- `main`: release branch.
- `dev`: currently points at the same commit as `main`; keep only if it is
  actively used.
- `backup-before-rewrite`: older history not on `main`.

To archive the backup branch without losing it:

```bash
git tag -a archive/backup-before-rewrite-2026-10-24 \
  backup-before-rewrite -m "Archive backup-before-rewrite"
git push origin archive/backup-before-rewrite-2026-10-24
git push origin --delete backup-before-rewrite
```

Do this only after confirming the tag exists on the remote. Deleting a branch
is reversible through the tag, but do it deliberately.

## First release notes

`0.6.0` closes the gap from the published `0.4.2`:

- 41 skills, 31 core and 10 optional.
- 3 agents.
- The 0.6.0 evidence and cache-integrity changes.
- The LiteLLM security pin.
- Release archives and checksums.
- Correct package metadata for public npm, GitHub Packages, and PyPI.

After the release, update the GitHub repository description, topics, social
preview, and latest release. Add the registry links to the site and README.
Upload `web/social-preview.png` in GitHub repository Settings > Social preview;
the REST endpoint returned 404 during setup, so use the web UI.
