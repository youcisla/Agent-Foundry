# Testing

Canonical runner: **pytest**. Existing `unittest.TestCase` modules run under it
unchanged; CI runs the same command as local development.

## Commands

```bash
# Windows
.venv/Scripts/python.exe -m pip install -e ".[dev]"
.venv/Scripts/python.exe -m pytest tests -q

# macOS / Linux
python -m pip install -e ".[dev]"
python -m pytest tests -q
```

Run from the repository root with `python -m pytest` (not bare `pytest`) so
`tests.provider_stub` resolves as `tests.provider_stub`. CI runs exactly
`python -m pytest tests -q`.

## Isolation

`tests/conftest.py` applies an autouse fixture to every pytest test:

- `HOME`, `USERPROFILE`, and `XDG_CONFIG_HOME` point at a throwaway directory
  for the whole session, set before `agent_foundry` is imported because
  `agent_foundry/config.py` resolves `CONFIG_PATH` and `LOG_DB_PATH` from
  `Path.home()` at import time. No test writes the real user home.
- `AGENT_FOUNDRY_*` and `AF_*` environment variables are captured and restored
  around each test.
- The indexer cache is invalidated and the planner graph/semantic caches are
  cleared before each test.

The default suite is offline: no provider or network call is expected, and
live/paid tests are skipped by default (below).

## Live and paid tests

Tests marked `live` or `paid` are opt-in:

```bash
python -m pytest tests -q                    # skips both markers
AGENT_FOUNDRY_RUN_LIVE=1 python -m pytest tests -q -m live
AGENT_FOUNDRY_RUN_PAID=1 python -m pytest tests -q -m paid
```

Markers are registered in `pyproject.toml` under `[tool.pytest.ini_options]`.

## Order independence

Compare collected identities and outcomes across selections:

```bash
python -m pytest tests -q --collect-only | tail -1
python -m pytest tests -q
python -m pytest tests/test_policy_segments.py tests/test_contracts.py tests/test_core.py -q
python -m pytest tests/test_core.py tests/test_contracts.py tests/test_policy_segments.py -q
```

A different collected count or a different pass/fail set means order
dependence; investigate instead of accepting the pass count.

## CI matrix (`.github/workflows/ci.yml`)

- `test`: Ubuntu, Windows, macOS × Python 3.10 and 3.14 × Node 22.14 (engines
  floor) and 24. Installs `-e ".[dev]"`, runs the canonical suite, then the
  installer layout test.
- `intermediate`: Python 3.11–3.13 on Ubuntu, weekly schedule and manual
  dispatch only.
- `audit`: Python 3.14, installs the hashed `requirements-ci.txt` and runs
  `pip_audit`.
- `quality`: unchanged gates (provenance, skill lint, eval, catalog, encoding,
  generated artifacts).

All actions are SHA-pinned in the existing style.

## Tooling pins

- `pyproject.toml` dev extra: `pytest==8.4.2`.
- `requirements-ci.in` / `requirements-ci.txt`: hashed `pip-audit==2.10.1`,
  `ftfy==6.3.1`, `pytest==8.4.2`. Regenerate with:

  ```bash
  uv pip compile requirements-ci.in --generate-hashes --universal -o requirements-ci.txt
  ```

  The lock targets Python >=3.11 (its `filelock==4.2.4` pin excludes 3.10);
  the 3.10 test leg installs the `.[dev]` extra instead.

## Supply-chain inventory approach (T47, partial)

- **Shipped Python inventory.** In a clean environment run
  `python -m pip install -e .` then `python -m pip list --format=freeze`, and
  record the date and Python version. Compare that inventory with the resolved
  environment of the CI `audit` job; the runtime floors in `pyproject.toml`
  mean the resolved set can move between installs.
- **Advisory review.** `pip_audit` in the hashed audit job is the recurring
  scan. Revalidate any finding against primary sources (advisory database
  entries, upstream security policy, release notes) before changing a pin, and
  record the reviewer, reason, and review date. A clean scan is not evidence
  that a version is safe in general.
- **Action pinning.** Every GitHub Action in `ci.yml` is pinned to a commit SHA
  with a version comment; Dependabot groups update proposals for review rather
  than auto-merging floating tags.
- **A pin is not proof of safety.** An exact pin (`litellm==1.106.2`) or a
  hashed lock prevents silent substitution and drift; it does not prove the
  pinned artifact is free of vulnerabilities or that the project is the only
  user of it. Exceptions need a reason, owner, and expiry.
  `scripts/nox.sh` is a lint heuristic, not authorship or license proof.
- This document records the approach only. No dependency versions were changed
  to produce it.
