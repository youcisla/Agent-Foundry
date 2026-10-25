"""Engram-style N-gram fingerprints, gate scoring and instinct lookup."""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from pathlib import Path

from .connections import connect
from .identity import current_project_id
from .migrations import init_db

# Engram-style N-gram constants
ENGRAM_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "that",
        "this",
        "with",
        "from",
        "how",
        "what",
        "when",
        "why",
        "where",
        "which",
        "your",
        "have",
        "will",
        "can",
        "are",
        "not",
        "but",
        "all",
        "was",
        "out",
        "use",
    }
)


ENGRAM_N = 3  # trigrams


ENGRAM_HEADS = 3


def _normalize_text(prompt: str) -> str:
    """Canonicalize before hashing: NFKC, casefold, strip accents, collapse space."""
    text = unicodedata.normalize("NFKC", prompt or "").casefold()
    text = "".join(ch for ch in unicodedata.normalize("NFD", text) if not unicodedata.combining(ch))
    return " ".join(text.split())


def _ngram_tokens(prompt: str) -> list[str]:
    """Unicode-aware tokens. Non-Latin prompts must not hash to an empty string."""
    tokens = re.findall(r"[^\W_]+", _normalize_text(prompt), flags=re.UNICODE)
    return [t for t in tokens if len(t) >= 3 and t not in ENGRAM_STOPWORDS]


def _ngram_hashes(prompt: str) -> tuple[str, str, str]:
    """Ordered trigram fingerprints under three independent salts.

    Ordered: repetition and sequence matter. Empty tuple when the prompt has
    fewer than N usable tokens.
    """
    tokens = _ngram_tokens(prompt)
    if len(tokens) < ENGRAM_N:
        return ("", "", "")
    ngrams = [" ".join(tokens[i : i + ENGRAM_N]) for i in range(len(tokens) - ENGRAM_N + 1)]
    canonical = "\n".join(ngrams).encode("utf-8")
    return tuple(
        hashlib.sha1(str(head).encode("ascii") + b"|" + canonical).hexdigest()[:16]
        for head in range(ENGRAM_HEADS)
    )


# Package-internal alias: learning uses this name so it never
# imports a private helper.
ngram_hashes = _ngram_hashes


def _ngram_hash(prompt: str) -> str:
    """Legacy head-0 fingerprint. Prefer `_ngram_hashes`."""
    return _ngram_hashes(prompt)[0]


def _legacy_hash(prompt: str) -> str:
    """Pre-v7 fingerprint: ASCII tokens, sorted set of trigrams."""
    tokens = [
        t for t in re.findall(r"[a-z]{3,}", (prompt or "").lower()) if t not in ENGRAM_STOPWORDS
    ]
    if len(tokens) < ENGRAM_N:
        return ""
    ngrams = [" ".join(tokens[i : i + ENGRAM_N]) for i in range(len(tokens) - ENGRAM_N + 1)]
    canonical = "\n".join(sorted(set(ngrams))).encode("utf-8")
    return hashlib.sha1(canonical).hexdigest()[:16]


def _match_count(stored: tuple[str | None, ...], heads: tuple[str, str, str]) -> int:
    return sum(1 for a, b in zip(stored, heads, strict=False) if a and b and a == b)


def _is_legacy_single_head(stored: tuple[str | None, ...]) -> bool:
    return bool(stored[0]) and not stored[1] and not stored[2]


def _gate_score(prompt: str, pattern: str) -> float:
    """Keyword overlap gate in [0,1]; a hash hit alone is not a routing decision."""
    prompt_tokens = set(_ngram_tokens(prompt))
    pattern_tokens = {
        t for t in re.findall(r"[^\W_]+", _normalize_text(pattern), flags=re.UNICODE) if len(t) >= 3
    }
    if not pattern_tokens:
        return 0.0
    overlap = len(prompt_tokens & pattern_tokens) / len(pattern_tokens)
    return round(1.0 / (1.0 + math.exp(-6.0 * (overlap - 0.3))), 4)


def engram_lookup(
    db_path: Path,
    prompt: str,
    min_confidence: float = 0.25,
    project_id: str | None = None,
    min_project_samples: int = 3,
) -> dict | None:
    """Multi-head Engram lookup. Returns the best approved instinct or None.

    A row matches when at least two heads agree. Legacy rows with only head 0
    match on head 0 alone until they are relearned. Project rows outrank global
    rows only once they have `min_project_samples` evidence.
    """
    init_db(db_path)
    pid = current_project_id(project_id)
    heads = _ngram_hashes(prompt)
    legacy = _legacy_hash(prompt)
    if not heads[0]:
        return None
    conn = connect(db_path, isolation_level=None)
    try:
        rows = conn.execute(
            """SELECT id, source_skill_id, trigger_pattern, confidence, samples,
                      scope, project_id, ngram_hash, ngram_hash2, ngram_hash3
               FROM instincts
               WHERE approved = 1 AND confidence >= ?
                 AND (ngram_hash = ? OR ngram_hash2 = ? OR ngram_hash3 = ?)
                 AND ((scope = 'global' AND project_id IS NULL)
                      OR (scope = 'project' AND project_id = ?))""",
            (min_confidence, heads[0], heads[1], heads[2], pid),
        ).fetchall()
        if legacy and legacy not in heads:
            rows += conn.execute(
                """SELECT id, source_skill_id, trigger_pattern, confidence, samples,
                          scope, project_id, ngram_hash, ngram_hash2, ngram_hash3
                   FROM instincts
                   WHERE approved = 1 AND confidence >= ?
                     AND ngram_hash = ? AND ngram_hash2 IS NULL
                     AND ((scope = 'global' AND project_id IS NULL)
                          OR (scope = 'project' AND project_id = ?))""",
                (min_confidence, legacy, pid),
            ).fetchall()
    finally:
        conn.close()

    candidates = []
    for row in rows:
        stored = (row[7], row[8], row[9])
        matched = _match_count(stored, heads)
        legacy_match = bool(legacy and stored[0] == legacy and _is_legacy_single_head(stored))
        if (
            matched < 2
            and not (matched == 1 and _is_legacy_single_head(stored))
            and not legacy_match
        ):
            continue
        project_ok = bool(
            pid and row[5] == "project" and row[6] == pid and (row[4] or 0) >= min_project_samples
        )
        candidates.append((project_ok, row[3], row[4], row))

    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    row = candidates[0][3]
    return {
        "id": row[0],
        "skill_id": row[1],
        "trigger_pattern": row[2],
        "confidence": row[3],
        "samples": row[4],
        "scope": row[5],
        "gate_score": _gate_score(prompt, row[2]),
        "matched_via": "engram",
    }
