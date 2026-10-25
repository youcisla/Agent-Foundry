"""One failure contract shared by the daemon, the CLI, and machine clients.

Failure kinds are stable strings. Each one maps to exactly one HTTP status, one
documented CLI exit code, and a retryable flag. The daemon returns the status;
the CLI derives the exit code; documentation (docs/outcome-contract.md) lists
both tables. Keeping the map in one stdlib-only module avoids importing FastAPI
from the CLI and avoids two drifting copies.

Additive by design: response bodies keep their existing fields and gain
`failure_kind`, `request_id`, and `retryable`.
"""

from __future__ import annotations

from typing import Any

# Failure kind -> HTTP status returned by the daemon.
FAILURE_STATUS: dict[str, int] = {
    "invalid_request": 400,
    "unauthorized": 401,
    "policy": 403,
    "unknown_skill": 404,
    "not_found": 404,
    "attest": 409,
    "budget": 409,
    "session_conflict": 409,
    "index_missing": 409,
    "content_missing": 409,
    "conflict": 409,
    "overloaded": 503,
    "schema": 422,
    "provider": 502,
    "timeout": 504,
    "internal": 500,
}

# Failure kind -> documented CLI exit code (0 is success; 2 is Click usage).
FAILURE_EXIT_CODES: dict[str, int] = {
    "invalid_request": 6,
    "unauthorized": 10,
    "policy": 3,
    "unknown_skill": 4,
    "not_found": 4,
    "attest": 5,
    "budget": 5,
    "session_conflict": 5,
    "index_missing": 5,
    "content_missing": 5,
    "conflict": 5,
    "schema": 6,
    "provider": 7,
    "timeout": 8,
    "overloaded": 5,
    "internal": 9,
}

# HTTP status -> failure kind for errors raised outside a model result.
STATUS_KINDS: dict[int, str] = {
    400: "invalid_request",
    401: "unauthorized",
    403: "policy",
    404: "not_found",
    409: "conflict",
    422: "schema",
    429: "overloaded",
    500: "internal",
    502: "provider",
    503: "overloaded",
    504: "timeout",
}

RETRYABLE_KINDS = frozenset({"provider", "timeout", "overloaded", "internal"})

# The daemon could be started/authenticated but the request may still be
# running; a blind retry can spend tokens again.
TRANSPORT_EXIT_CODE = 10

EXIT_CODE_TABLE = {
    0: "success",
    1: "generic failure or refused outcome",
    2: "usage error (Click)",
    3: "policy denied",
    4: "not found (unknown skill / session / row)",
    5: "conflict (budget, attestation, concurrency, missing index)",
    6: "invalid request (bad input or schema)",
    7: "provider failure",
    8: "timeout",
    9: "internal error",
    10: "transport/auth failure (daemon unreachable, bad token)",
}


def status_for(kind: str | None) -> int:
    """HTTP status for a failure kind; unknown kinds are internal errors."""
    return FAILURE_STATUS.get(kind or "", 500)


def exit_code_for(kind: str | None = None, *, status: int | None = None) -> int:
    """CLI exit code for a failure kind, falling back to the HTTP status."""
    if kind and kind in FAILURE_EXIT_CODES:
        return FAILURE_EXIT_CODES[kind]
    if status is not None:
        if status in STATUS_KINDS:
            return FAILURE_EXIT_CODES.get(STATUS_KINDS[status], 1)
        if 400 <= status < 500:
            return 6
        if status >= 500:
            return 9
    return 1


def kind_for_status(status: int) -> str:
    """Failure kind implied by an HTTP status code."""
    if status in STATUS_KINDS:
        return STATUS_KINDS[status]
    return "internal" if status >= 500 else "invalid_request"


def retryable_for(kind: str | None) -> bool:
    return (kind or "") in RETRYABLE_KINDS


def error_envelope(
    kind: str,
    request_id: str,
    message: str | None = None,
    *,
    retryable: bool | None = None,
) -> dict[str, Any]:
    """The additive failure fields every daemon error response carries."""
    return {
        "failure_kind": kind,
        "request_id": request_id,
        "retryable": retryable_for(kind) if retryable is None else bool(retryable),
        "error": message or kind.replace("_", " "),
    }
