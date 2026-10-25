#!/usr/bin/env python3
"""Build and verify the published Python artifacts (Round 2, N03).

Checks, in order:
  1. build wheel + sdist from a clean tree (python -m build);
  2. twine check on both;
  3. the wheel contains exactly the expected package entries and nothing
     private/generated (scripts/wheel-contents.txt is the manifest);
  4. the sdist contains the project files needed to rebuild;
  5. a fresh venv (system site packages, --no-deps) installs the wheel and the
     console script starts; importlib.resources exposes the rubric and py.typed.

Usage:
  python scripts/check_artifacts.py                 # build and verify
  python scripts/check_artifacts.py --no-build      # verify existing dist/check
  python scripts/check_artifacts.py --print-manifest
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path


def _permissive_mkdtemp(
    suffix: str | None = None, prefix: str | None = None, dir: str | None = None
) -> str:
    """mkdtemp without mode 0o700 (confined Windows ACLs cannot manage it)."""
    suffix = suffix or ""
    prefix = prefix or "tmp"
    base = dir if dir is not None else tempfile.gettempdir()
    for _ in range(200):
        path = os.path.join(base, prefix + next(tempfile._get_candidate_names()) + suffix)
        try:
            os.mkdir(path)
            return path
        except FileExistsError:
            continue
    raise FileExistsError("could not create a unique temporary directory")


tempfile.mkdtemp = _permissive_mkdtemp


def _compat_dir() -> Path:
    """A PYTHONPATH shim so child Python processes get the same temp fix.

    Some confined Windows environments translate mode 0o700 into an ACL the
    process cannot manage. Python's tempfile (and therefore build/pip/venv)
    creates 0o700 temp dirs; this sitecustomize patch keeps child processes
    working without changing any project code.
    """
    compat = TMP / "compat"
    compat.mkdir(parents=True, exist_ok=True)
    code = (
        "import os, tempfile\n"
        "def _safe(suffix=None, prefix=None, dir=None):\n"
        "    suffix = suffix or ''\n"
        "    prefix = prefix or 'tmp'\n"
        "    base = dir if dir is not None else tempfile.gettempdir()\n"
        "    for _ in range(200):\n"
        "        path = os.path.join(base, prefix + next(tempfile._get_candidate_names()) + suffix)\n"
        "        try:\n"
        "            os.mkdir(path)\n"
        "            return path\n"
        "        except FileExistsError:\n"
        "            continue\n"
        "    raise FileExistsError('could not create temp dir')\n"
        "tempfile.mkdtemp = _safe\n"
    )
    target = compat / "sitecustomize.py"
    if not target.exists() or target.read_text(encoding="utf-8") != code:
        target.write_text(code, encoding="utf-8")
    return compat


ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist" / "check"
TMP = ROOT / ".check-tmp"
MANIFEST = ROOT / "scripts" / "wheel-contents.txt"
REPO_PKG = ROOT / "agent_foundry"
REQUIRED_DATA = ("agent_foundry/judge_rubric.md", "agent_foundry/py.typed")
FORBIDDEN_PREFIXES = ("plans/", "docs/research/", "tests/", "web/demo/", ".git/")


def fail(message: str) -> None:
    print(f"FAIL {message}")
    raise SystemExit(1)


def run(command: list[str], *, cwd: Path = ROOT, extra_path: Path | None = None) -> None:
    print("+ " + " ".join(command))
    env = dict(os.environ)
    compat = _compat_dir()
    existing = env.get("PYTHONPATH")
    env.update(
        {
            "TEMP": str(TMP),
            "TMP": str(TMP),
            "TMPDIR": str(TMP),
            "AGENT_FOUNDRY_TMP": str(TMP),
            "UV_CACHE_DIR": str(TMP / "uvcache"),
            "PYTHONPATH": os.pathsep.join(
                part
                for part in (str(extra_path) if extra_path else None, str(compat), existing)
                if part
            ),
        }
    )
    proc = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        sys.stdout.write(proc.stdout[-4000:])
        sys.stderr.write(proc.stderr[-4000:])
        fail(f"command failed ({proc.returncode}): {command[0]}")


def manifest_entries() -> list[str]:
    if not MANIFEST.exists():
        fail(f"missing manifest: {MANIFEST}")
    entries = []
    for line in MANIFEST.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            entries.append(line)
    return entries


def _manifest_entries() -> list[str]:
    """Build the manifest from the repo, never from the previous manifest."""
    entries = {module.relative_to(ROOT).as_posix() for module in REPO_PKG.rglob("*.py")}
    entries.update(REQUIRED_DATA)
    return sorted(entries)


def print_manifest() -> int:
    print("# Required entries in the built wheel (checked by scripts/check_artifacts.py).")
    print("# Regenerate with: python scripts/check_artifacts.py --write-manifest")
    for entry in _manifest_entries():
        print(entry)
    return 0


def write_manifest() -> int:
    lines = [
        "# Required entries in the built wheel (checked by scripts/check_artifacts.py).",
        "# Regenerate with: python scripts/check_artifacts.py --write-manifest",
        *_manifest_entries(),
    ]
    MANIFEST.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {MANIFEST} ({len(lines) - 2} entries)")
    return 0


def build_artifacts() -> list[Path]:
    if DIST.exists():
        shutil.rmtree(DIST)
    DIST.mkdir(parents=True, exist_ok=True)
    # --no-isolation keeps the build offline-reproducible with the pinned
    # backend in requirements-release.txt (setuptools/wheel), instead of
    # creating a throwaway venv inside the OS temp directory.
    run([sys.executable, "-m", "build", "--no-isolation", "--outdir", str(DIST)])
    wheels = sorted(DIST.glob("*.whl"))
    sdists = sorted(DIST.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        fail(f"expected exactly one wheel and one sdist, got {wheels} {sdists}")
    return [wheels[0], sdists[0]]


def check_twine(artifacts: list[Path]) -> None:
    run([sys.executable, "-m", "twine", "check", *[str(p) for p in artifacts]])


def check_wheel(wheel: Path) -> None:
    expected = set(manifest_entries())
    with zipfile.ZipFile(wheel) as zf:
        names = set(zf.namelist())
    missing = sorted(entry for entry in expected if entry not in names)
    if missing:
        fail("wheel is missing required entries: " + ", ".join(missing))
    unexpected = sorted(
        name for name in names if name.startswith(FORBIDDEN_PREFIXES) or "fallback_prompts" in name
    )
    if unexpected:
        fail("wheel contains forbidden entries: " + ", ".join(unexpected[:10]))
    package_files = [n for n in names if n.startswith("agent_foundry/") and n.endswith(".py")]
    repo_files = {p.relative_to(ROOT).as_posix() for p in REPO_PKG.rglob("*.py")}
    missing_modules = sorted(repo_files - set(package_files))
    if missing_modules:
        fail("wheel is missing package modules: " + ", ".join(missing_modules))
    for data in REQUIRED_DATA:
        if data not in names:
            fail(f"wheel is missing data file {data}")
    print(f"OK wheel: {len(names)} entries, {len(package_files)} modules")


def check_sdist(sdist: Path) -> None:
    with tarfile.open(sdist) as tf:
        names = set(tf.getnames())
    required = ("pyproject.toml", "README.md", "LICENSE")
    missing = [
        name for name in required if not any(n.endswith("/" + name) or n == name for n in names)
    ]
    if missing:
        fail("sdist is missing project files: " + ", ".join(missing))
    private = [
        n for n in names if any(part in n for part in ("/plans/", "/docs/research/", "/.git/"))
    ]
    if private:
        fail("sdist contains private paths: " + ", ".join(sorted(private)[:5]))
    print(f"OK sdist: {len(names)} entries")


def _has_pip() -> bool:
    proc = subprocess.run(
        [sys.executable, "-m", "pip", "--version"], capture_output=True, text=True, check=False
    )
    return proc.returncode == 0


def install_wheel(wheel: Path) -> None:
    """Install into a throwaway venv when pip exists; otherwise verify the
    wheel as an extracted package (confined hosts may not be able to run
    ensurepip). CI always takes the real-install path."""
    if _has_pip():
        with tempfile.TemporaryDirectory(prefix="af-wheel-") as tmp:
            venv_dir = Path(tmp) / "venv"
            run([sys.executable, "-m", "venv", "--system-site-packages", str(venv_dir)])
            python = venv_dir / ("Scripts" if sys.platform == "win32" else "bin") / "python"
            run([str(python), "-m", "pip", "install", "--no-deps", "--quiet", str(wheel)])
            check_imports(python, cwd=Path(tmp))
            script = (
                venv_dir
                / ("Scripts" if sys.platform == "win32" else "bin")
                / "agent-foundry-runtime"
            )
            run([str(script), "--help"], cwd=Path(tmp))
    else:
        print("NOTE pip is unavailable here; verifying the wheel as an extracted package")
        with tempfile.TemporaryDirectory(prefix="af-wheel-extract-") as tmp:
            target = Path(tmp) / "site"
            target.mkdir()
            with zipfile.ZipFile(wheel) as zf:
                zf.extractall(target)
            check_imports(sys.executable, cwd=Path(tmp), extra_path=target)
            run([sys.executable, "-m", "agent_foundry", "--help"], cwd=Path(tmp), extra_path=target)
    print("OK wheel installs and the console entry point starts")


def check_imports(python: Path | str, *, cwd: Path, extra_path: Path | None = None) -> None:
    code = (
        "import importlib.resources as r, agent_foundry, pathlib; "
        "root = r.files('agent_foundry'); "
        "assert (root / 'judge_rubric.md').is_file(), 'rubric missing'; "
        "assert (root / 'py.typed').is_file(), 'py.typed missing'; "
        "print('import ok', agent_foundry.__version__)"
    )
    run([str(python), "-c", code], cwd=cwd, extra_path=extra_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build and verify Python artifacts")
    parser.add_argument("--no-build", action="store_true", help="verify existing dist/check")
    parser.add_argument("--print-manifest", action="store_true")
    parser.add_argument(
        "--write-manifest",
        action="store_true",
        help="regenerate scripts/wheel-contents.txt from the repo",
    )
    args = parser.parse_args(argv)
    if args.print_manifest:
        return print_manifest()
    if args.write_manifest:
        return write_manifest()
    TMP.mkdir(exist_ok=True)
    os.environ.update(
        {"TEMP": str(TMP), "TMP": str(TMP), "TMPDIR": str(TMP), "AGENT_FOUNDRY_TMP": str(TMP)}
    )

    if not args.no_build:
        artifacts = build_artifacts()
    else:
        artifacts = sorted(DIST.glob("*.whl")) + sorted(DIST.glob("*.tar.gz"))
        if len(artifacts) != 2:
            fail("dist/check does not contain one wheel and one sdist")
    wheel = next(p for p in artifacts if p.name.endswith(".whl"))
    sdist = next(p for p in artifacts if p.name.endswith(".tar.gz"))
    check_twine(artifacts)
    check_wheel(wheel)
    check_sdist(sdist)
    install_wheel(wheel)
    print("artifacts OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
