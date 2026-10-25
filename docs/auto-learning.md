# Auto-Learning System

Agent Foundry ships two manual tools for turning session work into reusable
material. Neither tool is wired into a harness automatically:

1. **Session artifact** (`hooks/session-end.sh`) — write a structured
   session-distill artifact under `plans/sessions/`.
2. **On-demand extraction** (`scripts/auto-extract.sh`) — turn a session's
   observed patterns into a skill draft under `plans/skills/drafts/`.

Both write only inside the private `plans/` tree, which is gitignored and is
not scanned by the catalog, installer, site generator, or package build.
Nothing reaches `skills/` without a deliberate human promotion.

## 1. Session Artifact (`hooks/session-end.sh`)

### What it does

Reads a transcript (stdin or `--transcript PATH`) and writes:

```
plans/sessions/YYYY-MM-DD-<short-name>.md
```

The artifact has the `session-distill` sections: what we did, decisions made,
files changed, open questions, patterns observed, next session.

By default it stores no transcript and calls no model. Two explicit opt-ins
change that:

| Variable | Effect |
|---|---|
| `AGENT_FOUNDRY_SESSION_PERSIST=1` | Appends the raw transcript to the artifact |
| `AGENT_FOUNDRY_SESSION_DISTILL=1` | Sends the transcript to the local daemon for model distillation |

Both can also be set in `${AGENT_FOUNDRY_SESSION_CONFIG:-~/.config/agent-foundry/session-end.conf}`
as `KEY=VALUE` lines. The environment wins when both are set.

### Distillation and fallback

With `DISTILL=1`, the script asks the local daemon at
`http://127.0.0.1:8765/loop` to distill the transcript. The request JSON is
built by `python3`'s `json` module, not by string interpolation. The returned
`output` is used only when the response is a JSON object, `success` is not
`false`, and `output` is a non-empty string. Every other outcome leaves the
artifact labeled `manual placeholder`, with the reason recorded in the header
and in the Distilled summary section. A missing daemon, a missing `curl`, or a
missing `python3` never fails the artifact write.

### Raw transcript opt-in

With `PERSIST=1`, the transcript is appended with pattern-based redaction for
common API keys, GitHub tokens, and `secret`/`password`/`token` assignments.
Redaction is a safety net, not a guarantee. The artifact is private but may
still contain sensitive text; review it before sharing.

### Wiring

`hooks/hooks.json` registers only the `SessionStart` bootstrap. It does not
register `session-end.sh` or `session-closeout.sh`. Invoke the session
artifact manually:

```bash
bash hooks/session-end.sh --transcript ./transcript.json
```

If you add a `SessionEnd` hook in your own harness settings, keep it opt-in:
make sure the harness actually passes a transcript, and set `PERSIST` and
`DISTILL` deliberately. Hook event names and payload shapes differ by harness
and are not tested by this repository.

## 2. On-Demand Skill Extraction (`scripts/auto-extract.sh`)

### What it does

Reads a session doc's `## Patterns observed` section and writes a draft skill
to:

```
plans/skills/drafts/<name>/SKILL.md
```

The draft carries `status: draft`, `source: local`, and TODOs for a human to
fill in. The script refuses to write outside `plans/`.

### Usage

```bash
./scripts/auto-extract.sh plans/sessions/2026-07-20-debug-payment-webhook.md
./scripts/auto-extract.sh --latest        # use the most recent session
./scripts/auto-extract.sh --list          # list available sessions
```

### Promotion (manual)

```
1. Fill in the trigger phrase, procedure, anti-patterns, and verification checks
2. Run ./.venv/Scripts/python.exe scripts/foundry-eval.py --target <draft>/SKILL.md
3. Move the folder to skills/core/<name> and change status: draft to active
4. Run bash scripts/validate.sh
5. Regenerate hooks/skill-index.txt
```

A draft that has not passed the evaluator is not a skill. It is a note with
frontmatter.

## How they work together

```
Session work
   |
[1] session-end.sh (manual) -> plans/sessions/<date>.md
   |
Review "Patterns observed"
   |
[2] auto-extract.sh -> plans/skills/drafts/<name>/SKILL.md
   |
Human review + foundry-eval gate
   |
Promote to skills/core/<name>/ + regenerate skill index
```

## Limitations

- `session-end.sh` expects JSONL-like `"role": "user"` / `"content": "..."`
  records to derive a short name. Other formats fall back to `session`.
- `auto-extract.sh` reads only the `## Patterns observed` section. It does not
  call a model and does not validate the draft's quality.
- Distillation quality depends on the local daemon and its configured model.
  Treat model-distilled text as a draft to review, not as a record of fact.
- There is no automatic promotion, and no path writes into `skills/core`
  without a human moving the folder.

## Anti-patterns

- Treating a placeholder artifact as a finished distillation.
- Enabling `PERSIST` or `DISTILL` without understanding what leaves the
  session or what is written to disk.
- Sharing a redacted transcript without reading it first.
- Promoting an auto-extracted draft without reading it or running the gates.
