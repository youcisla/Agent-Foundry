#!/usr/bin/env bash
# install.sh — Thin bash wrapper that delegates to install.js (Node).
# Uses a sibling install.js when running from a checkout or installed package;
# otherwise acquires the published package explicitly through npx.

set -euo pipefail

if ! command -v node >/dev/null 2>&1; then
  echo "Node.js 22.14+ is required. Install from https://nodejs.org/" >&2
  exit 1
fi
if ! node -e 'const [a,b]=process.versions.node.split(".").map(Number);process.exit(a>22||(a===22&&b>=14)?0:1)'; then
  echo "Node.js 22.14+ is required (found $(node --version)). Install from https://nodejs.org/" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"

if [ -f "$SCRIPT_DIR/install.js" ]; then
  INSTALL_JS="$SCRIPT_DIR/install.js"
  # Convert MSYS/Git Bash POSIX path to Windows path for native node.exe.
  case "$(uname -s 2>/dev/null || echo Windows)" in
    MINGW*|CYGWIN*|MSYS*)
      if command -v cygpath >/dev/null 2>&1; then
        INSTALL_JS="$(cygpath -w "$INSTALL_JS")"
      fi
      ;;
  esac
  exec node "$INSTALL_JS" "$@"
fi

if ! command -v npx >/dev/null 2>&1; then
  echo "npx not found. Install Node.js 22.14+ (includes npm and npx) from https://nodejs.org/" >&2
  exit 1
fi
exec npx --yes --package @youcisla/agent-foundry agent-foundry-install "$@"
