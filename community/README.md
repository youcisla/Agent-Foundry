# Community Skills

Contributions are welcome. The repository ships skills in two roots:

- `skills/core/` — installed by default
- `skills/optional/` — installed only when selected

There is no separate community directory. A contributed skill is placed in the
root that matches how it should be installed.

## Adding a skill

1. Fork the repository.
2. Add `skills/core/<your-skill>/SKILL.md` or
   `skills/optional/<your-skill>/SKILL.md` as a direct child of that root.
   Harnesses scan `<root>/<skill>/SKILL.md`, so never add a grouped parent
   folder.
3. Follow `docs/authoring.md`. The folder name must match the frontmatter
   `name`, use lowercase words separated by single hyphens, and include
   `name`, `description`, `version`, `license`, `author`, `status`, and
   `source`.
4. Open a pull request. CI runs the gates automatically.

## Quality gates

`scripts/check.py` is the only gate entry point. The contributor scope runs
the fast gates plus the offline tests:

```bash
python scripts/new-skill.py my-skill --category optional   # scaffold
python scripts/check.py --contributor                      # gates
```

Individual compatibility shims remain available for a single check:

```bash
python scripts/foundry-lint.py --target skills/optional/<your-skill>
bash scripts/nox.sh
python scripts/foundry-eval.py
```

- `scripts/new-skill.py` — scaffolds the frontmatter and required sections and
  runs the content lint on the new folder.
- `scripts/foundry-lint.py` — frontmatter fields, folder/name match, trigger
  clause, required sections, body size and prohibited tool vocabulary.
- `scripts/nox.sh` — provenance: no external project names, copied prose, or
  unlicensed assets.
- `scripts/foundry-eval.py` — static quality evaluation of the whole catalog.

## Draft, review, promote

- Draft privately: `python scripts/new-skill.py my-skill --draft` writes to
  `.agent-foundry-drafts/` (gitignored, not installed).
- Review: a maintainer reviews accuracy, scope, originality and duplication.
- Promote: move the folder under `skills/<category>/`, set `status: active`,
  then run `python scripts/check.py --contributor`.

## Requirements

- One trigger phrase in the description, matching the evaluator pattern.
- A procedure with concrete steps, at least two anti-patterns, and a
  verification checklist specific to the skill.
- No claim about a script, hook, or service that the repository does not ship.
  State the manual fallback instead.
- MIT license by default. Do not copy code or prose from another project.
- Keep the body concise. The house target is 150 lines and 8 KB; move detail
  into `references/`.

## Review

A maintainer reviews the skill for accuracy, scope, and originality. A passing
gate run is necessary but does not replace review. Skills that duplicate an
existing skill are redirected to the existing owner rather than merged.
