"""Shared test isolation: reset module-level state, env, and user-home writes.

Sandbox-safe temp handling (N05): tempfile.mkdtemp creates directories with mode
0o700, which some confined Windows environments translate into an ACL the test
process cannot write to. _safe_mkdtemp keeps the uniqueness contract but creates
the directory with the platform default permissions. Pytest's own basetemp is
redirected below the repository so tmp_path never depends on the global temp
directory.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent

# Install the permissive mkdtemp before anything (pytest plugins included) can
# create a 0o700 temp directory.
_ORIGINAL_MKDTEMP = tempfile.mkdtemp


def _safe_mkdtemp(
    suffix: str | None = None, prefix: str | None = None, dir: str | None = None
) -> str:
    suffix = suffix or ""
    prefix = prefix or "tmp"
    base = dir if dir is not None else tempfile.gettempdir()
    for _ in range(200):
        name = prefix + next(tempfile._get_candidate_names()) + suffix
        path = os.path.join(base, name)
        try:
            os.mkdir(path)
            return path
        except FileExistsError:
            continue
    raise FileExistsError("could not create a unique temporary directory")


tempfile.mkdtemp = _safe_mkdtemp


def pytest_configure(config: pytest.Config) -> None:
    """Keep tmp_path under the repository so confined hosts can write to it.

    A fresh top-level directory per process avoids two problems at once:
    agents may run pytest concurrently in the same checkout (pytest wipes its
    basetemp), and nesting under a shared parent can inherit an ACL the
    confined process cannot write to. The directory is created with platform
    default permissions via _safe_mkdtemp.
    """
    if not getattr(config.option, "basetemp", None):
        base = _safe_mkdtemp(prefix=f".pytest-tmp-{os.getpid()}-", dir=str(_REPO_ROOT))
        config.option.basetemp = base


_ENV_PREFIXES = ("AGENT_FOUNDRY_", "AF_")

# Redirect HOME before agent_foundry is imported: config.py resolves
# CONFIG_PATH/LOG_DB_PATH from Path.home() at import time.
_TEST_HOME = Path(_safe_mkdtemp(prefix="af-test-home-"))
os.environ["HOME"] = str(_TEST_HOME)
os.environ["USERPROFILE"] = str(_TEST_HOME)  # ntpath.expanduser ignores HOME
os.environ["XDG_CONFIG_HOME"] = str(_TEST_HOME / ".config")


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TEST_HOME, ignore_errors=True)


@pytest.fixture(autouse=True)
def _reset_runtime_state():
    """Kill order dependence: module caches, env overrides, budget state."""
    saved = {k: v for k, v in os.environ.items() if k.startswith(_ENV_PREFIXES)}
    try:
        from agent_foundry import indexer

        indexer.invalidate_cache()
    except Exception:
        pass
    try:
        from agent_foundry import planner

        planner._GRAPH_CACHE.clear()
        planner._SEM_CACHE.update({"key": None, "model": None, "ids": [], "vectors": []})
    except Exception:
        pass
    yield
    for key in list(os.environ):
        if key.startswith(_ENV_PREFIXES):
            os.environ.pop(key, None)
    os.environ.update(saved)


def pytest_collection_modifyitems(config, items):
    """Keep the default suite offline; live/paid tests are opt-in."""
    gates = {
        "live": "AGENT_FOUNDRY_RUN_LIVE",
        "paid": "AGENT_FOUNDRY_RUN_PAID",
    }
    for item in items:
        for marker, env_var in gates.items():
            if item.get_closest_marker(marker) and os.environ.get(env_var) != "1":
                item.add_marker(pytest.mark.skip(reason=f"{marker} test: set {env_var}=1 to run"))
