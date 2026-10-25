#!/usr/bin/env bash
# install.sh: install Agent Foundry skills into a harness (macOS / Linux / Git Bash).
#
# Skills only: this requires Node.js 22.14+ and never installs Python.
# The runtime is a separate, explicit step:
#   pip install agent-foundry-runtime && agent-foundry-runtime init
#
# Idempotent: re-run to update.

set -euo pipefail

if ! command -v node >/dev/null 2>&1; then
  echo "ERROR: Node.js 22.14+ is required for the skill installer." >&2
  echo "       Runtime-only installs need no Node: pip install agent-foundry-runtime" >&2
  exit 1
fi
if ! node -e 'const [a,b]=process.versions.node.split(".").map(Number);process.exit(a>22||(a===22&&b>=14)?0:1)'; then
  echo "ERROR: Node.js 22.14+ is required (found $(node --version))." >&2
  exit 1
fi

# Profiles were retired in favor of two independent lanes. Keep the old variable
# as a deprecation notice instead of silently changing its meaning.
case "${AF_PROFILE:-}" in
  "")
    ;;
  minimal|core|full)
    echo "NOTE: AF_PROFILE is retired; skills install by default and the runtime is separate:" >&2
    echo "      pip install agent-foundry-runtime && agent-foundry-runtime init" >&2
    ;;
  *)
    echo "ERROR: unknown AF_PROFILE '$AF_PROFILE' (profiles are retired)." >&2
    echo "       Skills install by default; install the runtime with pip install agent-foundry-runtime." >&2
    exit 1
    ;;
esac

# Prefer the installer shipped beside this script when run from a checkout.
SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

run_installer() {
  if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/scripts/install.js" ]; then
    local install_js="$SCRIPT_DIR/scripts/install.js"
    case "$(uname -s 2>/dev/null || echo Windows)" in
      MINGW*|CYGWIN*|MSYS*)
        if command -v cygpath >/dev/null 2>&1; then
          install_js="$(cygpath -w "$install_js")"
        fi
        ;;
    esac
    node "$install_js" "$@"
    return
  fi
  if ! command -v npx >/dev/null 2>&1; then
    echo "ERROR: npx not found; install Node.js 22.14+ (includes npm/npx)." >&2
    exit 1
  fi
  npx --yes --package @youcisla/agent-foundry agent-foundry-install "$@"
}

run_installer "$@" || exit $?

echo
echo "Skills installed."
echo "Runtime (CLI, daemon, MCP) is a separate, optional step:"
echo "  pip install agent-foundry-runtime"
echo "  agent-foundry-runtime init"
