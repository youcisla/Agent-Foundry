#!/usr/bin/env bash
# session-end.sh - write a session-distill artifact under plans/sessions/.
#
# Manual by default: no raw transcript is stored and no model is called.
# Both behaviors are explicit opt-ins, from the environment or from
# ${AGENT_FOUNDRY_SESSION_CONFIG:-~/.config/agent-foundry/session-end.conf}:
#
#   AGENT_FOUNDRY_SESSION_PERSIST=1   attach the raw transcript to the artifact
#   AGENT_FOUNDRY_SESSION_DISTILL=1   ask the local daemon to distill (model call)
#
# The config file is KEY=VALUE lines; the environment wins when both are set.
# This script is not registered in hooks/hooks.json. Invoke it manually, or
# wire it into a harness hook yourself after reading the transcript contract.
#
# Usage:
#   bash session-end.sh                    # reads transcript from stdin
#   bash session-end.sh --transcript PATH  # reads from explicit file
#   bash session-end.sh --date YYYY-MM-DD  # override date (for re-runs)
#
# Exit codes:
#   0 - artifact written, or nothing to do
#   1 - invalid arguments or unwritable artifact path

set -e

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SESSIONS_DIR="$REPO_ROOT/plans/sessions"
TRANSCRIPT=""
DATE_OVERRIDE=""

# Parse args
while [[ $# -gt 0 ]]; do
  case "$1" in
    --transcript=*) TRANSCRIPT="${1#*=}" ;;
    --transcript)    TRANSCRIPT="$2"; shift ;;
    --date=*)        DATE_OVERRIDE="${1#*=}" ;;
    --date)          DATE_OVERRIDE="$2"; shift ;;
    --help|-h)
      grep "^#" "$0" | sed 's/^# \?//'
      exit 0
      ;;
    *) echo "Unknown arg: $1" >&2; exit 1 ;;
  esac
  shift
done

# Opt-ins: environment first, then the user-owned config file.
PERSIST="${AGENT_FOUNDRY_SESSION_PERSIST:-}"
DISTILL="${AGENT_FOUNDRY_SESSION_DISTILL:-}"
CONFIG_FILE="${AGENT_FOUNDRY_SESSION_CONFIG:-$HOME/.config/agent-foundry/session-end.conf}"
if [[ -f "$CONFIG_FILE" ]]; then
  while IFS='=' read -r key value; do
    key="${key%%[[:space:]]*}"
    value="${value%%#*}"
    value="${value//[[:space:]]/}"
    case "$key" in
      AGENT_FOUNDRY_SESSION_PERSIST) [[ -z "$PERSIST" ]] && PERSIST="$value" ;;
      AGENT_FOUNDRY_SESSION_DISTILL) [[ -z "$DISTILL" ]] && DISTILL="$value" ;;
    esac
  done < "$CONFIG_FILE"
fi
[[ "$PERSIST" == "1" ]] && PERSIST=1 || PERSIST=0
[[ "$DISTILL" == "1" ]] && DISTILL=1 || DISTILL=0

# Ensure sessions directory exists
mkdir -p "$SESSIONS_DIR"

# 1. Copy the transcript to a private temp file. It is never written to the
# artifact unless AGENT_FOUNDRY_SESSION_PERSIST=1.
TMP_TRANSCRIPT="$(mktemp "${TMPDIR:-/tmp}/af-transcript.XXXXXX")"
TMP_REQUEST=""
trap 'rm -f "$TMP_TRANSCRIPT" ${TMP_REQUEST:+"$TMP_REQUEST"}' EXIT

if [[ -n "$TRANSCRIPT" && -f "$TRANSCRIPT" ]]; then
  cp "$TRANSCRIPT" "$TMP_TRANSCRIPT"
elif [[ ! -t 0 ]]; then
  cat > "$TMP_TRANSCRIPT"
else
  echo "session-end: no transcript provided via stdin or --transcript, nothing to do" >&2
  exit 0
fi

TRANSCRIPT_BYTES=$(wc -c < "$TMP_TRANSCRIPT" | tr -d ' ')
if (( TRANSCRIPT_BYTES < 100 )); then
  echo "session-end: transcript too short (${TRANSCRIPT_BYTES} bytes), skipping" >&2
  exit 0
fi

# 2. Determine the date
DATE="${DATE_OVERRIDE:-$(date +%Y-%m-%d)}"

# 3. Generate a short name from the first non-empty user message
SHORT_NAME=$(grep -oE '"role":[[:space:]]*"user"' -A 1 "$TMP_TRANSCRIPT" | tail -1 | \
  grep -oE '"content":"[^"]*"' | head -1 | \
  sed 's/"content":"//; s/"$//; s/[^a-zA-Z0-9]/-/g; s/--*/-/g; s/^-//; s/-$//' | \
  cut -c1-40)
[[ -z "$SHORT_NAME" ]] && SHORT_NAME="session"

# 4. Build the artifact path (avoid collisions by appending -N)
OUT="$SESSIONS_DIR/${DATE}-${SHORT_NAME}.md"
N=1
while [[ -f "$OUT" ]]; do
  OUT="$SESSIONS_DIR/${DATE}-${SHORT_NAME}-${N}.md"
  N=$((N+1))
done

# 5. Optional model distillation (explicit opt-in; no other path calls a model).
DISTILLED=""
DISTILL_STATUS="manual placeholder - fill in with the session-distill skill"
if [[ "$DISTILL" == "1" ]]; then
  DISTILL_STATUS="manual placeholder - distillation was requested but did not return valid output"
  if ! command -v curl >/dev/null 2>&1 || ! command -v python3 >/dev/null 2>&1; then
    DISTILL_STATUS="manual placeholder - distillation requested but curl/python3 is unavailable"
  else
    TMP_REQUEST="$(mktemp "${TMPDIR:-/tmp}/af-request.XXXXXX")"
    python3 - "$TMP_TRANSCRIPT" > "$TMP_REQUEST" <<'PY'
import json
import sys

with open(sys.argv[1], "r", encoding="utf-8", errors="replace") as fh:
    transcript = fh.read()

prompt = (
    "Distill this working session into a Markdown artifact with exactly these "
    "sections: What we did, Decisions made, Files changed, Open questions, "
    "Patterns observed, Next session. Be specific and cite file paths where "
    "they appear. Do not invent facts.\n\n--- SESSION TRANSCRIPT ---\n"
    + transcript
)
json.dump({"prompt": prompt, "judge": False}, sys.stdout)
PY

    RESPONSE="$(curl -fsS --max-time 60 -X POST "http://127.0.0.1:8765/loop" \
      -H "Content-Type: application/json" \
      --data-binary "@$TMP_REQUEST" 2>/dev/null || true)"
    if [[ -n "$RESPONSE" ]]; then
      DISTILLED="$(printf '%s' "$RESPONSE" | python3 -c '
import json
import sys

try:
    data = json.load(sys.stdin)
except ValueError:
    sys.exit(0)
if not isinstance(data, dict) or data.get("success") is False:
    sys.exit(0)
output = data.get("output")
if isinstance(output, str) and output.strip():
    sys.stdout.write(output)
' 2>/dev/null || true)"
    fi
    if [[ -n "$DISTILLED" ]]; then
      DISTILL_STATUS="model-distilled by the local daemon; review before relying on it"
    fi
  fi
fi

# 6. Raw transcript is attached only on explicit opt-in. Redaction is
# pattern-based, not a guarantee; the artifact stays under private plans/.
if [[ "$PERSIST" == "1" ]]; then
  PERSIST_STATUS="attached below (private plans/; pattern-based redaction, review before sharing)"
else
  PERSIST_STATUS="not stored (opt-in: AGENT_FOUNDRY_SESSION_PERSIST=1)"
fi

redact_transcript() {
  sed -E \
    -e 's/(sk-[A-Za-z0-9_-]{4})[A-Za-z0-9_-]+/\1[REDACTED]/g' \
    -e 's/(gh[pousr]_[A-Za-z0-9]{4})[A-Za-z0-9_]+/\1[REDACTED]/g' \
    -e 's/(([Aa][Pp][Ii][_-]?[Kk][Ee][Yy]|[Ss][Ee][Cc][Rr][Ee][Tt]|[Pp][Aa][Ss][Ss][Ww][Oo][Rr][Dd]|[Tt][Oo][Kk][Ee][Nn])[[:space:]]*[=:][[:space:]]*)[^[:space:]"]+/\1[REDACTED]/g' \
    "$1"
}

{
  cat <<EOF
# Session: $DATE - $SHORT_NAME

> Written by hooks/session-end.sh on $DATE.
> Distillation: $DISTILL_STATUS.
> Raw transcript: $PERSIST_STATUS.

## What we did
<!-- One bullet per concrete change -->

## Decisions made
<!-- Format: **Decision**: ... because ... -->

## Files changed
<!-- One line per file -->

## Open questions
<!-- Punted questions; carry into next session -->

## Patterns observed
<!-- Reusable insights; feed into knowledge-extract -->

## Next session
<!-- Specific, not vague. With a file:line if applicable. -->
EOF

  if [[ -n "$DISTILLED" ]]; then
    printf '\n---\n\n## Distilled summary\n\n%s\n' "$DISTILLED"
  else
    printf '\n---\n\n## Distilled summary\n\n_Not distilled: %s._\n' "$DISTILL_STATUS"
  fi

  if [[ "$PERSIST" == "1" ]]; then
    printf '\n## Raw transcript (explicit opt-in)\n\n```\n'
    redact_transcript "$TMP_TRANSCRIPT"
    printf '```\n'
  fi
} > "$OUT"

echo "session-end: wrote $OUT" >&2
exit 0
