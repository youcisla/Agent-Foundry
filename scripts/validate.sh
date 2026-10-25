#!/usr/bin/env bash
# validate.sh - compatibility shim.
#
# The canonical skill lint lives in scripts/foundry-lint.py and runs through the
# one gate entry point: scripts/check.py --gate content-lint. This shim keeps
# existing invocations working and is read-only (it never regenerates site data).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

exec "${PYTHON:-python3}" scripts/check.py --gate content-lint "$@"
