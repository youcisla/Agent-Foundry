# Contributing

Agent Foundry takes skills, agents, docs and runtime changes. The goal of this
guide is that a stranger can make one valid change and run the same gates CI
runs, without reading the whole repository.

Last verified: 2026-10-25 against `scripts/check.py` scopes and
`scripts/new-skill.py`.

## Before you start

- Read [AGENTS.md](AGENTS.md) for the repository rules.
- Privacy: `plans/` and `docs/research/` are private and gitignored. Do not
  copy their content into code, docs, the site, packages or pull requests.
- Original work only: no copied prose, code, names or unlicensed assets from
  other projects. The provenance gate enforces the mechanical part of this.

## One command for the gates

`scripts/check.py` is the only gate entry point. CI, release and contributor
checks all go through it, so a green local run and a green CI run should use
the same command.

```bash
python scripts/check.py --list                 # show gates and scopes
python scripts/check.py --fast                 # inner loop (< 90 s)
python scripts/check.py --all                  # pre-merge / CI (< 6 min)
python scripts/check.py --contributor          # fast + offline pytest (< 3 min)
python scripts/check.py --gate content-lint    # one named gate
```

A skip is printed with a reason and is never counted as a pass for release.

## Add a skill

1. Scaffold it. The generator writes the required frontmatter and sections and
   runs the content lint on the new folder:

   ```bash
   python scripts/new-skill.py my-skill --category optional
   ```

2. Fill in the body. Keep the house target of 150 lines (500-line hard ceiling)
   and move detail into `references/`, linking every reference from the body.
   Follow [docs/authoring.md](docs/authoring.md).
3. Use exactly one trigger clause in the description ("Use when ...").
4. Check install layout: a skill is a direct child of
   `skills/core/` or `skills/optional/`; never add a grouped parent folder
   (see [docs/harness-compatibility.md](docs/harness-compatibility.md)).
5. Run the content and eval gates:

   ```bash
   python scripts/foundry-lint.py --target skills/optional/<your-skill>
   python scripts/foundry-eval.py
   ```

6. Add an evidence record for the skill (what it changes, when it fires, and one
   real example) as described in [docs/authoring.md](docs/authoring.md).

### Draft, review, promote

- Private drafting: `python scripts/new-skill.py my-skill --draft` writes to
  `.agent-foundry-drafts/`, which is gitignored. It is not installed and is not
  part of a pull request.
- Review: a maintainer checks accuracy, scope, originality and non-duplication
  before promotion.
- Promotion: move the folder under `skills/<category>/`, set
  `status: active`, and run `python scripts/check.py --contributor`. The
  generated `version: 0.1.0` is a starting point, not a promise.

## Version semantics for skills

- Frontmatter `version` records the material version of the skill body.
- Bump it when the behaviour changes: procedure, trigger, anti-patterns or
  checklist. Typo and formatting fixes do not need a bump.
- The lint enforces presence and format, not history. Say what changed in the
  pull request; a version number alone is not evidence.

## Change an agent

Agents live in `agents/<name>/AGENT.md` and follow the same frontmatter
contract. Run `python scripts/check.py --gate content-lint` after editing one.

## Runtime and tooling changes

- Runtime code: `agent_foundry/`; tests: `tests/`.
- Run `python scripts/check.py --all` before opening a pull request.
- Keep diffs small and keep the existing tests green. New behaviour needs a
  test; fixed behaviour needs a regression fixture.
- Do not commit generated web data, caches, build artifacts or lockfiles other
  than `requirements-ci.txt`.

## Pull requests

The pull request template lists the gates and the evidence a change must
include. A passing gate run is necessary but does not replace review.

## License

By contributing you agree your work is released under the MIT license of this
repository. See [LICENSE](LICENSE) and [LICENSES.md](LICENSES.md).
