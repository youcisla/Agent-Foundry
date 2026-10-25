## What this changes

<!-- One paragraph: the user-visible or maintainer-visible change. -->

## Scope

- [ ] Skill / agent content (which skills or agents)
- [ ] Runtime code (`agent_foundry/`)
- [ ] Tests
- [ ] Docs / packaging
- [ ] CI / release

## Privacy and originality

- [ ] No content from `plans/` or `docs/research/` is included.
- [ ] The change is original work; no copied prose, code, names or assets.
- [ ] Generated files, caches and build artifacts are not committed.

## Gates (paste the exact command and result)

- [ ] `python scripts/check.py --contributor` (content changes)
- [ ] `python scripts/check.py --all` (runtime or packaging changes)
- [ ] `python scripts/check.py --gate content-lint` (skill/agent changes)

## Evidence

- For a new or changed skill: what it changes, when it fires, one real example.
- For runtime behaviour: the failing test before, the passing test after.
- For docs: the command you ran or the file you checked.

## Version impact

- [ ] No version change needed
- [ ] Skill `version` bumped (behaviour change)
- [ ] Package version bump proposed (breaking/feature change)
