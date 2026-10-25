# ADR 0002: MCP server operability

Date: 2026-10-25
Status: accepted

## Context

The stdio MCP server shipped in 0.6 as a single-threaded line loop that ran
every tool call inline. That was adequate for short reads, but a paid
`execute` call can take minutes: while it ran, `ping`, `tools/list`, and
`resources/list` were blocked, clients had no progress signal, cancellation
had no defined behaviour, and results were one JSON text block with no declared
output schema. Clients also could not fetch a skill body as a resource, and
`initialize` advertised an empty capabilities object that described nothing.

Two options were considered:

1. Adopt the official MCP SDK (FastMCP) and let it own the transport.
2. Keep the dependency-free hand-rolled JSON-RPC server and add only the
   capabilities that are implemented and tested.

## Decision

Keep the hand-rolled server. The package is deliberately dependency-light and
the existing conformance tests pin the JSON-RPC envelope and error behaviour;
replacing the transport would add a dependency and a second contract for no
user-visible gain. The server now implements:

1. **Bounded worker pool.** `tools/call` requests are queued to at most
   `WORKER_COUNT` workers behind a `QUEUE_SIZE` bound; the reader thread keeps
   answering `ping`, `tools/list`, `resources/list`, `resources/read`, and
   cancellation notifications while calls run. A full queue returns a JSON-RPC
   error instead of growing threads without limit.
2. **Cancellation.** `notifications/cancelled` answers the request with
   `-32800 (request cancelled)` immediately. A blocking provider call cannot be
   interrupted in-process, so the late worker result is discarded rather than
   written twice; the client is never left waiting.
3. **Progress.** `tools/call` that carries `params._meta.progressToken`
   receives ordered `notifications/progress` messages for the start and finish
   of the call. No token, no notifications.
4. **Structured output.** `plan` and `execute` declare an `outputSchema`
   generated from their pydantic models (`PlanResponse`, `ExecuteResponse`) and
   return `structuredContent` that validates against it. There is no
   hand-written duplicate schema.
5. **Read-only resources.** `resources/list` lists `skill://<id>` entries for
   installed real skills and `resources/read` returns the SKILL.md body.
   Virtual fallback skills are not resources. Unknown URIs return
   `-32002 (resource not found)`.
6. **Truthful capabilities.** `initialize` advertises exactly `tools` and
   `resources`, both non-subscribing and non-list-changing; every advertised
   method is implemented and covered by `tests/test_mcp_operability.py`.

## Consequences

- The server stays stdlib-only and the JSON-RPC contract tests continue to
  pass unchanged.
- Cancellation is a client-visible contract but not a provider-side guarantee:
  the remote inference may still finish and bill. Documentation says so.
- The worker pool is intentionally small (2 workers, 16 waiting). Local agent
  clients issue one or two calls at a time; a larger pool would trade thread
  count for little. If a workload needs more, the constants are the seam.
- Prompt/elicitation/sampling capabilities are deliberately not advertised; they
  are not implemented, and empty capabilities are cheaper than lying ones.
