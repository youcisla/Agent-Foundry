# Cache key fields

## Identity fields

| Field | Why it changes identity |
|---|---|
| runtime version + git SHA | prompt assembly or validation code changed |
| dirty marker | uncommitted code cannot be reproduced |
| model revision | provider weights or serving stack changed |
| effective params | temperature, seed, max tokens, stop tokens |
| prompt/skill hash | the bytes sent changed |
| load bucket | latency regime changed with concurrency |
| format version | the stored value shape changed |

Length-prefix each field: `len(field) + ":" + field`, joined in a fixed order,
then hash once. A missing field is represented explicitly, never skipped.

## Key construction example

~~~python
parts = [run_version, dirty, model_revision, params, prompt_hash, bucket, "v3"]
key = sha256("|".join(f"{len(p)}:{p}" for p in parts).encode()).hexdigest()
~~~

## Invalidation matrix

| Event | Required action |
|---|---|
| Code or skill change | new runtime hash; old entries never match |
| Prompt or params change | new prompt hash |
| Value shape change | bump format version and miss old rows |
| Corruption or parse failure | treat as a miss and overwrite on success |
| Store over cap | evict by age before refusing a write |

## Failure behavior

A cache miss must be the safe default. Return null plus a reason such as
`expired`, `version_mismatch`, or `corrupt` so callers can measure hit rate
without guessing. Never block a request on cache maintenance.
