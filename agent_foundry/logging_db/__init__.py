"""SQLite logging with feedback + instincts schema.

Compatibility facade for the historical agent_foundry.logging_db module.
The implementation is split across modules in this package; every name that was
importable from the module is re-exported here unchanged.
"""

from __future__ import annotations

from .connections import _connect
from .engram import (
    ENGRAM_HEADS,
    ENGRAM_N,
    ENGRAM_STOPWORDS,
    _gate_score,
    _is_legacy_single_head,
    _legacy_hash,
    _match_count,
    _ngram_hash,
    _ngram_hashes,
    _ngram_tokens,
    _normalize_text,
    engram_lookup,
)
from .executions import (
    _jsonable,
    count_executions,
    finish_attempt,
    get_execution,
    get_execution_accounting,
    get_model_success_counts,
    get_stats,
    list_executions,
    log_execution,
    log_observation,
    log_policy_decision,
    set_feedback,
    start_attempt,
    update_execution_judge,
)
from .identity import (
    claim_request,
    complete_request,
    current_project_id,
    get_request,
)
from .instincts import (
    _overlap,
    approve_instinct,
    cluster_instincts,
    explain_instinct,
    list_instincts,
    write_proposals,
)
from .learning import (
    get_skill_weights,
    learn,
    learn_scoped,
    update_skill_weights,
)
from .migrations import (
    _set_version,
    _stored_version,
    init_db,
)
from .retention import (
    _prune_spill,
    prune_db,
)
from .schema import (
    MIGRATIONS,
    SCHEMA,
    SCHEMA_VERSION,
)
from .sessions import (
    claim_loop_session,
    commit_loop_turn,
    create_loop_session,
    get_loop_session,
    release_loop_claim,
    repair_stale_sessions,
    update_loop_session,
)

__all__ = [
    "ENGRAM_HEADS",
    "ENGRAM_N",
    "ENGRAM_STOPWORDS",
    "MIGRATIONS",
    "SCHEMA",
    "SCHEMA_VERSION",
    "_connect",
    "_gate_score",
    "_is_legacy_single_head",
    "_jsonable",
    "_legacy_hash",
    "_match_count",
    "_ngram_hash",
    "_ngram_hashes",
    "_ngram_tokens",
    "_normalize_text",
    "_overlap",
    "_prune_spill",
    "_set_version",
    "_stored_version",
    "approve_instinct",
    "claim_loop_session",
    "claim_request",
    "cluster_instincts",
    "commit_loop_turn",
    "complete_request",
    "count_executions",
    "create_loop_session",
    "current_project_id",
    "engram_lookup",
    "explain_instinct",
    "finish_attempt",
    "get_execution",
    "get_execution_accounting",
    "get_loop_session",
    "get_model_success_counts",
    "get_request",
    "get_skill_weights",
    "get_stats",
    "init_db",
    "learn",
    "learn_scoped",
    "list_executions",
    "list_instincts",
    "log_execution",
    "log_observation",
    "log_policy_decision",
    "prune_db",
    "release_loop_claim",
    "repair_stale_sessions",
    "set_feedback",
    "start_attempt",
    "update_execution_judge",
    "update_loop_session",
    "update_skill_weights",
    "write_proposals",
]
