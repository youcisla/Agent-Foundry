# Observation fields

## Fields

| Field | Meaning |
|---|---|
| `trace_digest` | canonical identity of the request and output |
| `request_meta_json` | model revision, runtime, hashes, roles, sizes |
| `phases_json` | inclusive stage durations in milliseconds |
| `judge_status` | ok / unparseable / call_failed / timeout |
| `failure_kind` | provider / schema / policy / attest / budget / internal |
| `output_ref` | full-output artifact; inline preview is bounded |

## Example rows

~~~jsonl
{"trace_digest":"sha256:...","model":"m1","tokens":1234,"cost_usd":0.004,"duration_s":2.1,"success":true,"fallback":false}
{"trace_digest":"sha256:...","model":"m2","success":false,"failure_kind":"provider","error":"timeout"}
~~~

## Retention and reads

History reads are bounded: newest first, a maximum row count, and no full
output bodies in the list view. Prompts are stored as hashes unless the user
opted in to content persistence. Deleting a run deletes its artifact pointer
and leaves an honest `result_unavailable` state in its place.
