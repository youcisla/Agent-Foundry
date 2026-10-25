#!/usr/bin/env bash
# session-closeout.sh - print a manual session-closeout reminder.
#
# This script is not registered in hooks/hooks.json and does not run
# automatically. Call it yourself before a handoff or at the end of a long
# session:
#
#   bash hooks/session-closeout.sh
#
# Then follow the session-closeout skill in your agent runtime. The reminder
# is advisory; skip a surface only when you can say why it does not apply.

echo "==> session-closeout: reconcile before ending the session"
echo "==> Skill: skills/core/session-closeout/SKILL.md"
echo "==> Surfaces: code, runtime, docs, rules, memory, workspace"
echo "==> If work is incomplete, leave a handoff note and list what remains"
