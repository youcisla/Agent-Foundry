"""Local daemon trust boundary: bearer token plus Host/Origin policy.

The token is created explicitly (serve path) and read-only everywhere else, so
verification never mutates the filesystem. It protects private reads and paid
or mutating operations from arbitrary local browser clients. This is local
process isolation, not a multi-user identity system.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path
from urllib.parse import urlsplit

TOKEN_ENV = "AGENT_FOUNDRY_DAEMON_TOKEN"
DEV_ENDPOINTS_ENV = "AGENT_FOUNDRY_DEV_ENDPOINTS"
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def token_path(cfg) -> Path:
    return Path(cfg.core.daemon_token_path).expanduser()


def read_token(cfg) -> str | None:
    """Load the token without creating or repairing it."""
    env = os.environ.get(TOKEN_ENV, "").strip()
    if env:
        return env
    try:
        value = token_path(cfg).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


def ensure_token(cfg) -> str:
    """Return the token, creating it owner-readable on first use.

    Explicit creation path: `serve` (daemon side) and the CLI client both call
    this before the first authenticated request.
    """
    existing = read_token(cfg)
    if existing:
        return existing
    path = token_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(token + "\n")
    try:  # Windows ACLs need icacls; this is best-effort POSIX hardening.
        os.chmod(path, 0o600)
    except OSError:
        pass
    return token


def token_matches(cfg, presented: str | None) -> bool:
    expected = read_token(cfg)
    if not expected or not presented:
        return False
    return hmac.compare_digest(expected, presented.strip())


def bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


def _hostname(value: str) -> str:
    name = urlsplit(f"//{value}").hostname or ""
    return name.lower()


def host_allowed(host_header: str | None, cfg) -> bool:
    """Reject DNS-rebinding hosts unless remote access was explicitly enabled."""
    if not host_header:
        return False
    if cfg.core.daemon_allow_remote:
        return True
    trusted = {h.lower() for h in cfg.core.daemon_trusted_hosts} | LOOPBACK_HOSTS
    return _hostname(host_header) in trusted


def origin_allowed(origin: str | None, cfg) -> bool:
    """Absent Origin (CLI/curl) is fine; browser origins must be local."""
    if origin is None or origin == "":
        return True
    if origin == "null":  # file:// pages and sandboxed frames
        return False
    if cfg.core.daemon_allow_remote:
        return True
    trusted = {h.lower() for h in cfg.core.daemon_trusted_hosts} | LOOPBACK_HOSTS
    return (urlsplit(origin).hostname or "").lower() in trusted


def dev_endpoints_enabled() -> bool:
    return os.environ.get(DEV_ENDPOINTS_ENV) == "1"


def config_fingerprint(cfg) -> str:
    """Stable non-secret identity so a client can detect a wrong daemon.

    Never include provider secrets or the token: paths, model routing, policy
    mode and port are enough to distinguish configurations.
    """
    try:
        config_path = str(Path(cfg.config_path).expanduser().resolve())
    except (OSError, TypeError):
        config_path = str(cfg.config_path or "")
    payload = {
        "config_path": config_path,
        "default_llm": cfg.core.default_llm,
        "fallback_llms": list(cfg.core.fallback_llms),
        "index_path": cfg.core.index_path,
        "skills_dir": cfg.core.skills_dir,
        "policy_mode": cfg.core.policy_mode,
        "attest_strict": bool(cfg.core.attest_strict),
        "daemon_port": cfg.core.daemon_port,
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]
