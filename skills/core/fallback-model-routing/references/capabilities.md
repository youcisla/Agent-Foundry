# Capability fields

## Fields

| Field | Effect |
|---|---|
| `context_window` | preflight rejects an over-context request |
| `supports_system_prompt` | false folds skill text into the user turn |
| `default_temperature` | used only when the caller omits temperature |
| `stop_tokens` | per mode: chat, fim, completion |
| `revision` | part of cache and score identity |
| `modes` | which request shapes the provider accepts |

## Chain construction

Order fallbacks by capability fit, not by price alone: a cheap model that
cannot hold the context is not a fallback, it is a second failure. Declare the
chain in configuration and record which entry answered.

## Failure contract

| Failure | Retry primary? | Try fallback? | Report |
|---|---|---|---|
| Rate limit / overload | after bounded backoff | yes | model used + attempts |
| Timeout | bounded attempts | yes | elapsed time, timeout reason |
| Auth/bad request | no | no | configuration error, fail closed |
| Schema invalid | one repair on same model | yes, if chain allows | schema status separately |

Capability mismatch is discovered in preflight, not after spending a call.
