# Constraint precedence

## Precedence order

1. Tool-call block (function calling or response format the backend enforces)
2. JSON Schema (validated after parsing)
3. Regex or grammar (a weaker structural check)

One constraint per request. Record whether the backend enforced it or only the
prompt did. Parse balanced braces; keep raw output on failure.

## Negotiation example

| Request | Best constraint | Why |
|---|---|---|
| Typed object, provider supports tools | tool-call block | backend enforces shape |
| Typed object, no tool support | JSON Schema + one repair | validation is real |
| Single token or enum | grammar/regex | smallest sufficient contract |
| Free prose with a required heading | prompt contract + lint | no machine shape claimed |

## Failure handling

On invalid output, allow exactly one repair attempt with the validation error
included, then fail closed. A retry without the error teaches nothing. Store
the raw output and the validation message so the failure is diagnosable.

## Backend vs prompt enforcement

A tool-call block is enforced by the serving stack; a JSON Schema you validate
yourself is enforced by your code; a prompt request is not enforced at all.
Record which layer enforced the constraint, because "the model usually follows
the schema" is not a contract and must not be reported as one.
