# Outcome contract

Agent Foundry reports what happened with stable machine-readable fields, mapped
HTTP status codes in the daemon, and stable process exit codes in the CLI. The
tables below are generated from `agent_foundry/errors.py`; a table test
(`tests/test_outcome_contract.py`) fails when the module and this document
drift apart.

## Failure envelope

Every daemon error response is the existing reply body plus four additive
fields, and every response carries an `X-Request-Id` header:

| Field | Meaning |
| --- | --- |
| `failure_kind` | Stable string from the table below; `null`/absent on success |
| `request_id` | Per-request id, also in `X-Request-Id` |
| `retryable` | Whether a later retry can plausibly succeed |
| `error` | Human-readable message (content-free for policy blocks) |

A failed result is never a `200` with `success: false` any more. The daemon
returns the mapped status and the same body, so old clients can still read the
fields they already knew.

## Daemon status map

| `failure_kind` | HTTP status | Retryable |
| --- | --- | --- |
| `invalid_request` | 400 (422 for schema validation) | no |
| `unauthorized` | 401 | no |
| `policy` | 403 | no |
| `unknown_skill` | 404 | no |
| `not_found` | 404 | no |
| `attest` | 409 | no |
| `budget` | 409 | no |
| `session_conflict` | 409 | no |
| `index_missing` | 409 | no |
| `content_missing` | 409 | no |
| `conflict` | 409 | no |
| `provider` | 502 | yes |
| `timeout` | 504 | yes |
| `overloaded` | 503 | yes |
| `internal` | 500 | yes |

Backpressure: when `core.daemon_max_concurrency` requests are already running,
`/execute` and `/loop` answer `503` with `Retry-After: 1` and
`failure_kind: overloaded`. The limit defaults to 8.

## CLI exit codes

| Code | Meaning |
| --- | --- |
| 0 | success |
| 1 | generic failure or a refused outcome |
| 2 | usage error (Click argument/option validation) |
| 3 | policy denied |
| 4 | not found (unknown skill, session, or row) |
| 5 | conflict (budget, attestation, concurrency, missing index/content) |
| 6 | invalid request (bad input or schema) |
| 7 | provider failure |
| 8 | timeout |
| 9 | internal error |
| 10 | transport or authentication failure |

`doctor` exits `1` when a required check fails (config, index, content, API
key) and `0` when all required checks pass; unreachable daemon is a warning.
`doctor --json` prints `{ok, config_path, checks[], content, exit_code}`.

## Machine-readable commands

`--json` is available on `status`, `doctor`, `session`, `index`, `prune`,
`instincts`, `verify`, `gate`, `eval`, and `cost-report`. The daemon
equivalent is the same body with the failure-envelope fields above.
`cost-report --actual --json` prints a versioned spend report (see
`agent_foundry/reporting.py`).

## Spend report schema

`agent-foundry cost-report --actual --json` prints a read-only report built
from the local execution log by `agent_foundry/reporting.py`. The shape is
versioned (`report_version`) and additive; it never contains prompts or
outputs.

```json
{
  "report_version": 1,
  "db": "C:/Users/me/.config/agent-foundry/executions.db",
  "db_exists": true,
  "db_readable": true,
  "since": "2026-10-01T00:00:00+00:00",
  "skill": null,
  "generated_at": "2026-10-25T12:00:00+00:00",
  "totals": {
    "executions": 12,
    "successes": 10,
    "failures": 2,
    "known_cost_usd": 0.1234,
    "unknown_cost_executions": 2,
    "cost_status_counts": {"reported": 8, "estimated": 2, "unknown": 2},
    "calls": 15,
    "unknown_cost_calls": 3,
    "tokens": 4200,
    "success_rate": 0.8333,
    "attempts": 12
  },
  "by_model": [{"model": "claude-sonnet-5-5", "executions": 10, "successes": 9, "failures": 1, "known_cost_usd": 0.11, "unknown_cost_executions": 1, "cost_status_counts": {}}],
  "by_skill": [{"skill_id": "api-design", "executions": 4, "known_cost_usd": 0.05}],
  "by_day": [{"day": "2026-10-24", "executions": 6, "known_cost_usd": 0.06}],
  "reliability": {
    "failure_kind_counts": {"none": 10, "provider": 2},
    "judge_status_counts": {"not_judged": 11, "ok": 1}
  }
}
```

Rules that tests pin:

- `known_cost_usd` sums only rows whose cost provenance is `reported` or
  `estimated`. Rows with `unknown` provenance appear in
  `unknown_cost_executions` and are never rendered as `$0` or folded into the
  known total; no price is invented for them.
- Legacy rows written before provenance existed have no `cost_status` and no
  call records, so they count as unknown.
- `--since` accepts `YYYY-MM-DD` or ISO 8601 and compares against the UTC
  timestamp stored in the log; `--skill` filters one skill. Both need
  `--actual`.
- A missing database is reported (`db_exists: false`) rather than created;
  the command works without an index and without network access.

`agent-foundry status --json` exposes the same distributions compactly under
`distributions` (`failure_kind`, `cost_status`, `judge_status`,
`attempts`, `successes`, `failures`, `unknown_cost_executions`,
`known_cost_usd`) plus `stats` and `content`.

## Config truth

- `core.retention_days` is the default window for `prune`; passing no
  `--older-than-days` uses it, and a value of 0 means "no default: pass the
  flag explicitly". `prune` still defaults to dry-run only when `--dry-run`
  is passed; it never deletes without either `--dry-run` or `--yes`.
- `AGENT_FOUNDRY_STRICT_CONFIG=1` (also `true`/`yes`/`on`) makes config
  loading fail closed: malformed TOML, unknown keys, invalid values, and
  schema-version mismatches raise instead of warning. Without it the same
  problems print a warning and keep defaults.
- `core.daemon_max_concurrency` bounds concurrent paid work; see above.

## Content-free runtime

The Python distribution ships the runtime, not the skill content. An install
whose index contains only the virtual fallback reports `content_missing`
(HTTP 409, CLI exit 5) on `plan` rather than silently routing to generic
reasoning, and `doctor` reports the content check as failed with the exact
installer command. See `INSTALL.md` for the two independent install lanes.
