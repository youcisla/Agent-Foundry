# Judge status contract

## Status contract

| Status | Meaning | Scores |
|---|---|---|
| `ok` | Parsed a JSON object | present |
| `unparseable` | Call succeeded, output had no object | absent |
| `call_failed` | Provider raised | absent |
| `timeout` | Deadline expired | absent |

A caller must branch on status before reading a score. The four facts are
independent: a timeout can coexist with a late valid response, and a parse
failure says nothing about answer quality.

## Reading a record

~~~python
if record["status"] != "ok":
    raise JudgeUnavailable(record["status"])
quality = min(record["correctness"], record["scope"], 10 - record["slop"])
~~~

## Failure rules

- Never coerce a missing score to 0 or 10; both are fabricated evidence.
- Store the rubric version and judge model fingerprint with every score.
- Re-scoring stored output must not re-run generation.
- A judge failure escalates to a human or a deterministic verifier, not to a
  cheaper judge chosen after seeing the failure.

## Escalation

When two of three attempts return a non-ok status, stop calling the judge and
report a judge outage. A judge that fails half the time is a broken dependency,
not a signal about the output. Escalation goes to a deterministic verifier or a
human reviewer, and the failure is recorded as an infrastructure fact.
