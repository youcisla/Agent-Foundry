#!/usr/bin/env bash
# publish.sh — Agent Foundry emergency local publish path.
#
# The release workflow (.github/workflows/release.yml) is the supported path.
# This script exists for recovery and is split into two explicit phases:
#
#   validation/preview (default) — gates + npm dry-run; mutates nothing
#   publish            (--publish) — bump, commit version surfaces, publish,
#                                    tag, and push
#
# Usage:
#   bash scripts/publish.sh                     # gates + preview only
#   bash scripts/publish.sh --publish           # patch bump + publish + tag
#   bash scripts/publish.sh --publish --no-bump
#   bash scripts/publish.sh --publish --version=minor
#   bash scripts/publish.sh --dry-run           # alias for the default preview

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

DO_PUBLISH=0
DO_BUMP=1
BUMP_TYPE="patch"

usage() {
  cat <<'EOF'
Usage: bash scripts/publish.sh [--publish] [--no-bump] [--dry-run] [--version=patch|minor|major]

  Default:      run quality gates and npm dry-run only; change nothing
  --publish     after the gates pass, bump, commit, publish to npm, tag, push
  --no-bump     with --publish: publish the current package.json version
  --version=X   with --publish: bump type patch (default), minor, or major
  --dry-run     same as the default (validation and preview only)
EOF
}

for arg in "$@"; do
  case "$arg" in
    --publish)    DO_PUBLISH=1 ;;
    --dry-run|--validate|--preview) DO_PUBLISH=0 ;;
    --no-bump)    DO_BUMP=0 ;;
    --version=*)  BUMP_TYPE="${arg#--version=}" ;;
    --help|-h)    usage; exit 0 ;;
    *) echo "Unknown arg: $arg" >&2; usage >&2; exit 2 ;;
  esac
done

case "$BUMP_TYPE" in
  patch|minor|major) ;;
  *) echo "Invalid --version=$BUMP_TYPE (expected patch, minor, or major)" >&2; exit 2 ;;
esac

# 1. Pre-flight
echo "=== Pre-flight ==="
if ! command -v node >/dev/null 2>&1; then
  echo "  ✗ node not found" >&2
  exit 1
fi
if ! command -v npm >/dev/null 2>&1; then
  echo "  ✗ npm not found" >&2
  exit 1
fi
echo "  ✓ node $(node --version), npm $(npm --version)"

# 2. Quality gates. One entry point, the same list CI and release run; piping
#    into tail would hide failures.
echo ""
echo "=== Quality gates ==="
python scripts/check.py --all
python scripts/check_artifacts.py
bash scripts/nox.sh

# 3. Version preview (read-only).
LOCAL_VER=$(node -p "require('./package.json').version")
PUBLISHED_VER=$(npm view @youcisla/agent-foundry version 2>/dev/null || echo "unpublished")
TARGET_VER="$LOCAL_VER"

echo ""
echo "=== Version ==="
echo "  local:     $LOCAL_VER"
echo "  published: $PUBLISHED_VER"

if [[ "$PUBLISHED_VER" != "unpublished" ]]; then
  if [[ "$LOCAL_VER" == "$PUBLISHED_VER" ]]; then
    if [[ $DO_BUMP -eq 1 ]]; then
      TARGET_VER=$(node -e '
        const [major, minor, patch] = require("./package.json").version.split(".").map(Number);
        const type = process.argv[1];
        const next = type === "major" ? [major + 1, 0, 0]
          : type === "minor" ? [major, minor + 1, 0]
          : [major, minor, patch + 1];
        console.log(next.join("."));
      ' "$BUMP_TYPE")
      echo "  next:      $TARGET_VER (would bump $BUMP_TYPE)"
    elif [[ $DO_PUBLISH -eq 1 ]]; then
      echo "  ERROR: $LOCAL_VER is already published; omit --no-bump to bump" >&2
      exit 1
    fi
  elif [[ "$(printf '%s\n%s\n' "$PUBLISHED_VER" "$LOCAL_VER" | sort -V | tail -1)" == "$LOCAL_VER" ]]; then
    echo "  local is ahead of published; no bump needed"
  else
    echo "  ERROR: local $LOCAL_VER is behind published $PUBLISHED_VER" >&2
    echo "         Pull the published version before publishing." >&2
    exit 1
  fi
fi

# 4. Dry-run preview. This performs no registry or repository write.
echo ""
echo "=== Dry-run ==="
npm publish --dry-run

if [[ $DO_PUBLISH -eq 0 ]]; then
  echo ""
  echo "Validation and preview only. Re-run with --publish to publish."
  exit 0
fi

# 5. Publish-mode checks, before anything mutates the repository.
echo ""
echo "=== Publish checks ==="
if ! npm whoami >/dev/null 2>&1; then
  echo "  ✗ not logged in. Run: npm login" >&2
  exit 1
fi
echo "  ✓ logged in as: $(npm whoami)"
if [[ -n "$(git status --short)" ]]; then
  echo "  ✗ working tree is dirty:" >&2
  git status --short | head -10 >&2
  echo "  Commit or stash before publishing." >&2
  exit 1
fi
echo "  ✓ clean"

# 6. Bump and commit only the version surfaces. Never `git add -u`: that
#    would sweep unrelated tracked changes into the release commit.
NEW_VER="$LOCAL_VER"
if [[ "$TARGET_VER" != "$LOCAL_VER" ]]; then
  npm version "$BUMP_TYPE" --no-git-tag-version
  python scripts/sync-version.py
  NEW_VER=$(node -p "require('./package.json').version")
  if [[ "$NEW_VER" != "$TARGET_VER" ]]; then
    echo "  ✗ expected $TARGET_VER after bump, found $NEW_VER" >&2
    exit 1
  fi
fi

VERSION_SURFACES=(
  package.json
  agent_foundry/__init__.py
  pyproject.toml
  .claude-plugin/plugin.json
  claude_code_plugin.json
  .codex-plugin/plugin.json
  .cursor-plugin/plugin.json
  README.md
  web/index.html
  web/demo/af-demo/index.html
  server.json
)
for path in "${VERSION_SURFACES[@]}"; do
  if [[ -f "$path" ]]; then
    git add -- "$path"
  fi
done
if ! git diff --cached --quiet; then
  git commit -m "chore: bump v$LOCAL_VER -> v$NEW_VER for npm publish"
fi

# 7. Create the tag locally before publishing. It is pushed only after the
#    publish succeeds, so a published version is never untagged and a failed
#    publish leaves no remote tag behind.
echo ""
echo "=== Tag ==="
TAG="v$NEW_VER"
if git rev-parse -q --verify "refs/tags/$TAG" >/dev/null; then
  if [[ "$(git rev-list -n 1 "$TAG")" != "$(git rev-parse HEAD)" ]]; then
    echo "  ✗ tag $TAG exists at a different commit" >&2
    exit 1
  fi
  echo "  tag $TAG already exists at HEAD"
else
  git tag -a "$TAG" -m "Release $TAG"
  echo "  created $TAG (not pushed yet)"
fi

# 8. Publish npm. Recovery path is npm-only: PyPI, GitHub Packages, MCP and
#    the GitHub release are completed by the tag-triggered release workflow.
echo ""
echo "=== Publishing @youcisla/agent-foundry@$NEW_VER ==="
echo "  NOTE: npm-only recovery; the release workflow completes other channels."
echo "  (npm will prompt for 2FA OTP if enabled)"
echo ""
if [[ -n "${NPM_CONFIG_OTP:-}" ]]; then
  npm publish --access public --otp="$NPM_CONFIG_OTP"
else
  npm publish --access public
fi

# 9. Push the commit and the tag after a successful publish.
echo ""
echo "=== Push ==="
git push origin HEAD:main
git push origin "$TAG"

# 10. Verify.
echo ""
if command -v agent-foundry >/dev/null 2>&1; then
  if agent-foundry --list >/dev/null 2>&1; then
    echo "  agent-foundry bin: ok"
  else
    echo "  agent-foundry bin: FAIL" >&2
    exit 1
  fi
fi

echo "  ✓ @youcisla/agent-foundry@$NEW_VER is live on npm"
echo "    https://www.npmjs.com/package/@youcisla/agent-foundry"
