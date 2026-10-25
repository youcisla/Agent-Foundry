#!/usr/bin/env python3
"""Compatibility shim: `scripts/foundry-eval.py` -> `scripts/foundry-lint.py`.

The content gate is `scripts/foundry-lint.py` (run through
`python scripts/check.py --gate content-lint`). This shim keeps the old
command name, flags and exit codes working for one release while callers
migrate. It contains no checks of its own.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _load_lint():
    spec = importlib.util.spec_from_file_location(
        "foundry_content_lint", SCRIPTS_DIR / "foundry-lint.py"
    )
    if spec is None or spec.loader is None:  # pragma: no cover - broken checkout
        raise SystemExit("foundry-eval: cannot load scripts/foundry-lint.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def main() -> int:
    return _load_lint().main(program="foundry-eval")


if __name__ == "__main__":
    raise SystemExit(main())
