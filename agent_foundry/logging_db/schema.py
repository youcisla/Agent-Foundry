"""Schema version and DDL for the execution log database.

SCHEMA is the current full DDL. MIGRATIONS is the append-only,
numbered upgrade list applied on top of SCHEMA to existing databases."""

from __future__ import annotations

SCHEMA_VERSION = 10


SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS executions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp DATETIME NOT NULL,
    skill_id TEXT NOT NULL,
    prompt TEXT NOT NULL,
    output TEXT,
    tokens_used INTEGER NOT NULL DEFAULT 0,
    duration_seconds REAL NOT NULL DEFAULT 0,
    success INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    planner_score REAL,
    was_fallback INTEGER NOT NULL DEFAULT 0,
    judge_corr REAL,
    judge_slop REAL,
    judge_scope REAL,
    judge_verdict TEXT,
    feedback INTEGER,
    cost_usd REAL NOT NULL DEFAULT 0,
    model TEXT,
    trace_digest TEXT,
    phases_json TEXT,
    repairs INTEGER NOT NULL DEFAULT 0,
    output_ref TEXT,
    judge_status TEXT,
    failure_kind TEXT,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    request_meta_json TEXT,
    run_config_json TEXT,
    cost_status TEXT,
    calls_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_executions_ts ON executions(timestamp);
CREATE INDEX IF NOT EXISTS idx_executions_skill ON executions(skill_id);

CREATE TABLE IF NOT EXISTS skill_weights (
    skill_id TEXT PRIMARY KEY,
    weight REAL NOT NULL DEFAULT 1.0,
    samples INTEGER NOT NULL DEFAULT 0,
    updated DATETIME NOT NULL
);

CREATE TABLE IF NOT EXISTS loop_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    prompt TEXT NOT NULL,
    skill_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    turns INTEGER NOT NULL DEFAULT 0,
    output TEXT,
    history_json TEXT,
    revision INTEGER NOT NULL DEFAULT 0,
    claim_id TEXT,
    claim_expires TEXT,
    created DATETIME NOT NULL,
    updated DATETIME NOT NULL
);

CREATE TABLE IF NOT EXISTS instincts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_skill_id TEXT NOT NULL,
    trigger_pattern TEXT NOT NULL,
    ngram_hash TEXT,                  -- head 0; kept for legacy matches
    ngram_hash2 TEXT,
    ngram_hash3 TEXT,
    confidence REAL NOT NULL DEFAULT 0.0,
    samples INTEGER NOT NULL DEFAULT 1,
    created DATETIME NOT NULL,
    last_seen DATETIME NOT NULL,
    approved INTEGER NOT NULL DEFAULT 0,
    scope TEXT NOT NULL DEFAULT 'global',
    project_id TEXT,
    successes INTEGER NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0,
    evidence_count INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_instincts_skill ON instincts(source_skill_id);
CREATE INDEX IF NOT EXISTS idx_instincts_ngram ON instincts(ngram_hash);

CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp DATETIME NOT NULL,
    project_id TEXT NOT NULL,
    skill_id TEXT NOT NULL,
    prompt_hash TEXT NOT NULL,
    prompt_excerpt TEXT NOT NULL,
    plan_json TEXT,
    outcome TEXT NOT NULL,
    judge_corr REAL,
    judge_slop REAL,
    judge_scope REAL,
    judge_verdict TEXT,
    cost_usd REAL NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_observations_project ON observations(project_id);
CREATE INDEX IF NOT EXISTS idx_observations_skill ON observations(skill_id);

CREATE TABLE IF NOT EXISTS policy_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp DATETIME NOT NULL,
    action_kind TEXT NOT NULL,
    decision TEXT NOT NULL,
    rule_id TEXT,
    detail TEXT,
    receipt_hash TEXT,
    binding_info TEXT
);

CREATE TABLE IF NOT EXISTS perf_stats (
    model TEXT NOT NULL,
    skill_id TEXT NOT NULL,
    load_bucket TEXT NOT NULL,
    format_version INTEGER NOT NULL,
    samples INTEGER NOT NULL DEFAULT 0,
    samples_ok INTEGER NOT NULL DEFAULT 0,
    samples_fail INTEGER NOT NULL DEFAULT 0,
    avg_ms_ok REAL NOT NULL DEFAULT 0,
    avg_ms_fail REAL NOT NULL DEFAULT 0,
    avg_prompt_tokens REAL NOT NULL DEFAULT 0,
    avg_completion_tokens REAL NOT NULL DEFAULT 0,
    avg_cached_tokens REAL NOT NULL DEFAULT 0,
    avg_cost_usd REAL NOT NULL DEFAULT 0,
    updated DATETIME NOT NULL,
    PRIMARY KEY (model, skill_id, load_bucket, format_version)
);

CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER,
    skill_id TEXT NOT NULL,
    model TEXT,
    dedupe_hash TEXT NOT NULL,
    parent_id INTEGER,
    round_idx INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    created DATETIME NOT NULL,
    updated DATETIME NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_attempts_dedupe ON attempts(dedupe_hash);

CREATE TABLE IF NOT EXISTS request_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id TEXT NOT NULL,
    project_id TEXT NOT NULL DEFAULT '',
    payload_digest TEXT NOT NULL,
    state TEXT NOT NULL,
    execution_id INTEGER,
    error TEXT,
    created DATETIME NOT NULL,
    updated DATETIME NOT NULL,
    UNIQUE(project_id, request_id)
);
"""


# Numbered, append-only. Never edit or reorder an applied entry.
MIGRATIONS: list[tuple[int, str]] = [
    (1, "ALTER TABLE executions ADD COLUMN feedback INTEGER"),
    (
        2,
        (
            "CREATE TABLE IF NOT EXISTS instincts ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "source_skill_id TEXT NOT NULL,"
            "trigger_pattern TEXT NOT NULL,"
            "confidence REAL NOT NULL DEFAULT 0.0,"
            "samples INTEGER NOT NULL DEFAULT 1,"
            "created DATETIME NOT NULL,"
            "last_seen DATETIME NOT NULL,"
            "approved INTEGER NOT NULL DEFAULT 0"
            ")"
        ),
    ),
    (3, "ALTER TABLE instincts ADD COLUMN ngram_hash TEXT"),
    (4, "ALTER TABLE executions ADD COLUMN cost_usd REAL NOT NULL DEFAULT 0"),
    (5, "ALTER TABLE instincts ADD COLUMN scope TEXT NOT NULL DEFAULT 'global'"),
    (5, "ALTER TABLE instincts ADD COLUMN project_id TEXT"),
    (5, "ALTER TABLE instincts ADD COLUMN successes INTEGER NOT NULL DEFAULT 0"),
    (5, "ALTER TABLE instincts ADD COLUMN failures INTEGER NOT NULL DEFAULT 0"),
    (5, "ALTER TABLE instincts ADD COLUMN evidence_count INTEGER NOT NULL DEFAULT 1"),
    (6, "ALTER TABLE executions ADD COLUMN model TEXT"),
    (6, "ALTER TABLE executions ADD COLUMN trace_digest TEXT"),
    (6, "ALTER TABLE executions ADD COLUMN phases_json TEXT"),
    (6, "ALTER TABLE executions ADD COLUMN repairs INTEGER NOT NULL DEFAULT 0"),
    (6, "ALTER TABLE executions ADD COLUMN output_ref TEXT"),
    (6, "ALTER TABLE executions ADD COLUMN judge_status TEXT"),
    (6, "ALTER TABLE executions ADD COLUMN failure_kind TEXT"),
    (6, "ALTER TABLE executions ADD COLUMN prompt_tokens INTEGER NOT NULL DEFAULT 0"),
    (
        6,
        "ALTER TABLE executions ADD COLUMN completion_tokens INTEGER NOT NULL DEFAULT 0",
    ),
    (6, "ALTER TABLE executions ADD COLUMN cached_tokens INTEGER NOT NULL DEFAULT 0"),
    (6, "ALTER TABLE executions ADD COLUMN request_meta_json TEXT"),
    (6, "ALTER TABLE executions ADD COLUMN run_config_json TEXT"),
    (6, "ALTER TABLE loop_sessions ADD COLUMN history_json TEXT"),
    (6, "ALTER TABLE policy_decisions ADD COLUMN binding_info TEXT"),
    (6, "ALTER TABLE instincts ADD COLUMN ngram_hash2 TEXT"),
    (6, "ALTER TABLE instincts ADD COLUMN ngram_hash3 TEXT"),
    (6, "CREATE INDEX IF NOT EXISTS idx_executions_digest ON executions(trace_digest)"),
    (6, "CREATE INDEX IF NOT EXISTS idx_instincts_ngram2 ON instincts(ngram_hash2)"),
    (6, "CREATE INDEX IF NOT EXISTS idx_instincts_ngram3 ON instincts(ngram_hash3)"),
    (
        7,
        (
            "CREATE TABLE IF NOT EXISTS perf_stats ("
            "model TEXT NOT NULL, skill_id TEXT NOT NULL, load_bucket TEXT NOT NULL,"
            "format_version INTEGER NOT NULL, samples INTEGER NOT NULL DEFAULT 0,"
            "samples_ok INTEGER NOT NULL DEFAULT 0, samples_fail INTEGER NOT NULL DEFAULT 0,"
            "avg_ms_ok REAL NOT NULL DEFAULT 0, avg_ms_fail REAL NOT NULL DEFAULT 0,"
            "avg_prompt_tokens REAL NOT NULL DEFAULT 0, avg_completion_tokens REAL NOT NULL DEFAULT 0,"
            "avg_cached_tokens REAL NOT NULL DEFAULT 0, avg_cost_usd REAL NOT NULL DEFAULT 0,"
            "updated DATETIME NOT NULL, PRIMARY KEY (model, skill_id, load_bucket, format_version))"
        ),
    ),
    (
        7,
        (
            "CREATE TABLE IF NOT EXISTS attempts ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER, skill_id TEXT NOT NULL,"
            "model TEXT, dedupe_hash TEXT NOT NULL, parent_id INTEGER,"
            "round_idx INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'pending',"
            "created DATETIME NOT NULL, updated DATETIME NOT NULL)"
        ),
    ),
    (7, "CREATE INDEX IF NOT EXISTS idx_attempts_dedupe ON attempts(dedupe_hash)"),
    (8, "ALTER TABLE loop_sessions ADD COLUMN revision INTEGER NOT NULL DEFAULT 0"),
    (8, "ALTER TABLE loop_sessions ADD COLUMN claim_id TEXT"),
    (8, "ALTER TABLE loop_sessions ADD COLUMN claim_expires TEXT"),
    (9, "ALTER TABLE executions ADD COLUMN cost_status TEXT"),
    (9, "ALTER TABLE executions ADD COLUMN calls_json TEXT"),
    # Historical rows predate provenance tracking; mark them rather than
    # leaving a NULL that could be mistaken for a reported zero.
    (9, "UPDATE executions SET cost_status = 'unknown' WHERE cost_status IS NULL"),
    # N09: caller request identity. One terminal row per (project, request_id);
    # never dispatched twice while the row is live.
    (
        10,
        (
            "CREATE TABLE IF NOT EXISTS request_keys ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "request_id TEXT NOT NULL,"
            "project_id TEXT NOT NULL DEFAULT '',"
            "payload_digest TEXT NOT NULL,"
            "state TEXT NOT NULL,"
            "execution_id INTEGER,"
            "error TEXT,"
            "created DATETIME NOT NULL,"
            "updated DATETIME NOT NULL,"
            "UNIQUE(project_id, request_id))"
        ),
    ),
]
