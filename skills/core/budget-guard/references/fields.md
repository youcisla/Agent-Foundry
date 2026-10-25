# Budget fields

## Fields

- `token_budget` - per-session aggregate ceiling.
- `per_call_token_budget` - single-call ceiling; 0 disables the per-call cap.
- `max_attempts` - distinct chain entries, not transport retries.
- `max_concurrency` - fan-out ceiling; unset means the harness default.
- `checkpoint_every` - durable progress cadence in paid calls.
- `cost_status` - reported, estimated, or unknown provenance for spend.

A field is only a ceiling when the loop reads it before dispatch. Storing a
value that no caller enforces is configuration theatre.

## Example configuration

~~~toml
[executor]
per_call_token_budget = 8000
token_budget = 50000
max_attempts = 3
max_concurrency = 2
checkpoint_every = 4
~~~

## Stop and report contract

When the next call could cross `token_budget`, stop and return a report with
the limit, the amount spent, the calls made (including retries and fallbacks),
and the items skipped. A run that says "done" without spend numbers is
unaudited. Keep the report in the run artifact, not only in a log line.
