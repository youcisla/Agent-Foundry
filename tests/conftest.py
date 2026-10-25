"""Shared test isolation: reset module-level state, env, and user-home writes."""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

_ENV_PREFIXES = ("AGENT_FOUNDRY_", "AF_")

# Redirect `~` before agent_foundry is imported: config.py resolves
# CONFIG_PATH/LOG_DB_PATH from Path.home() at import time.
_TEST_HOME = Path(tempfile.mkdtemp(prefix="af-test-home-"))
os.environ["HOME"] = str(_TEST_HOME)
os.environ["USERPROFILE"] = str(_TEST_HOME)  # ntpath.expanduser ignores HOME
os.environ["XDG_CONFIG_HOME"] = str(_TEST_HOME / ".config")


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TEST_HOME, ignore_errors=True)


@pytest.fixture(autouse=True)
def _reset_runtime_state():
    """Kill order dependence: module caches, env overrides, budget state."""
    saved = {k: v for k, v in os.environ.items()
             if k.startswith(_ENV_PREFIXES)}
    try:
        from agent_foundry import indexer
        indexer.invalidate_cache()
    except Exception:
        pass
    try:
        from agent_foundry import planner
        planner._GRAPH_CACHE.clear()
        planner._SEM_CACHE.update(
            {"key": None, "model": None, "ids": [], "vectors": []})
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
                item.add_marker(pytest.mark.skip(
                    reason=f"{marker} test: set {env_var}=1 to run"))
