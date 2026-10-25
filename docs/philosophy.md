# Philosophy

Agent Foundry is a curated, original set of agent-skill *disciplines*: small,
reusable rules that teach a model **how to think**, wrapped in a local
orchestrator that plans, dispatches, and measures. This document is the "why."

## The token-budget doctrine

We apply the same rules to ourselves that our skills preach:

- **Every skill is small.** The house target is 150 body lines and 8 KB,
  enforced by the repository's gates. The repository ceiling is 500 lines per
  `AGENTS.md`. Longer reference material goes in `references/`, never in the
  main body.
- **No force-loading.** Skills activate via their `description` frontmatter
  trigger. Hooks do not inject skill bodies into every session.
- **No duplication.** One idea, one skill. Overlapping skills get distinct
  jobs or a merge; the boundary map lives in `docs/authoring.md`.
- **No slop.** No emoji headers, no filler prose, no "in this implementation
  we..." sentences.

A skills repo about token efficiency that bloats context is self-refuting.

## Original authorship and licenses

Every skill, agent, hook, and script here is original work by the Agent Foundry
contributors unless its body says otherwise. The default license is MIT; the
per-skill `license` field is authoritative. Two optional skills record
Apache-2.0 for their text and for the upstream project they describe. We do not
vendor, fork, or republish other projects, and we preserve required upstream
attribution where a skill bridges an external tool.

Each skill carries a single `author` field. The repository-level statement
lives in `AUTHORSHIP.md`; the per-skill field wins if the two ever disagree.

## The curation criteria

A discipline earns a place in the catalog only if:

1. **It captures a non-obvious idea**, not just "use best practices."
2. **The idea is reusable** and fits in one skill body.
3. **We can verify it works** in a real workflow before shipping it.
4. **It survives the token budget**: it stays small, or it does not ship.

If a candidate fails any of these, it does not ship. The rationale for what
made the cut lives in `catalog/decisions.md` (internal design notes).

## The intake flow

New idea, then draft, verify, ship.

1. Draft from a real, repeated pattern, often via `session-distill` and
   `knowledge-extract`.
2. Write it small: one `Use when ...` trigger, within the house target, action
   verbs rather than tool names.
3. Run `scripts/foundry-eval.py` and `scripts/validate.sh`; both must pass.
4. Add a `CHANGELOG.md` entry and bump the version from `package.json`.
5. Self-test in a scratch harness and confirm the trigger fires.

## What the repository actually measures

The daemon records dispatch events and can attach a judge score to a run when
a judge is configured. That is operational telemetry, not proof that routing is
accurate. Routing quality is a claim we test with harness smoke tests and
evaluations; the repository does not publish a certified accuracy number.

## Original-work statement and good-faith review

Everything in this repository is authored by the Agent Foundry contributors
unless a skill states an upstream source. If you believe any material is
genuinely derived from your work, open an issue titled `AUTHORS REVIEW`; we
will review in good faith and revise or remove what is warranted.

## Why MIT by default

- We want unrestricted commercial use.
- Skills are short; explicit permission to share removes ambiguity.
- Authorship is attested per skill via the `author` field.
- Apache-2.0 is kept where an upstream attribution requires it.

## Why one small repo

Our edge is not size:

- **Single install**: one script installs the full set.
- **Curation**: a small, high-signal catalog rather than everything.
- **An inspectable runtime**: dispatches and judge scores are local and
  reviewable, not a hidden cloud metric.
- **Token-budget awareness**: every skill is small; the repo is small.

We are not trying to be the biggest. We are trying to be the most respectful of
your context window.
