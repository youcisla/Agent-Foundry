# Session Distill - Details

Deep material that was moved out of the main skill body to keep it under the 150-line cap.

## When to Run

| Trigger | Why |
|---------|-----|
| End of work session | Capture context before it fades |
| Before context-compaction | Preserve the most important things |
| After a long debug | Record what worked |
| Before handoff | Other agent/person needs the context |
| Weekly (Friday) | Distill the week into one doc |

## Optional Helper

`hooks/session-end.sh` is a manual helper, not a registered hook. It writes the
artifact only when invoked:

```bash
bash hooks/session-end.sh --transcript ./transcript.json
```

Raw transcript persistence and model distillation are separate environment
opt-ins (`AGENT_FOUNDRY_SESSION_PERSIST=1`,
`AGENT_FOUNDRY_SESSION_DISTILL=1`). Without them the helper stores no
transcript and calls no model. Do not add a `SessionEnd` hook unless the
harness is known to pass a transcript; hook payload shapes are harness-specific
and are not tested by this repository.

## Anti-patterns

- "I'll remember it" — you won't
- Writing a wall of prose (no signal)
- Decisions without "because" (can't revisit them)
- Skipping open questions (they vanish)
- No patterns observed (the most valuable section missed)

## Verification Checklist

- [ ] Output file is in `plans/sessions/YYYY-MM-DD-<name>.md`
- [ ] All sections filled (or explicitly "none")
- [ ] Every decision has a "because"
- [ ] Every open question has a specific next action
- [ ] At least one pattern observed (or "no patterns")
