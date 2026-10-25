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

All three must pass; CI runs them for every pull request:

```bash
bash scripts/nox.sh
bash scripts/validate.sh
python scripts/foundry-eval.py
```

- `scripts/nox.sh` — provenance: no external project names, copied prose, or
  unlicensed assets.
- `scripts/validate.sh` — frontmatter fields, folder/name match, and body size.
- `scripts/foundry-eval.py` — trigger phrase, body length, prohibited tool
  vocabulary, anti-patterns, and verification checklist.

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
