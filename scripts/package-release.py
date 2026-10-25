#!/usr/bin/env python3
"""Build the release archives and checksums.

Outputs, under dist/release/:
  agent-foundry-core-skills.zip
  agent-foundry-optional-skills.zip
  agent-foundry-agents.zip
  SHA256SUMS

Each skill archive puts <skill>/SKILL.md at the archive root so the result can
be copied into a harness skills directory as direct children. The agents
archive does the same for agent folders.

Publication boundary: only Git-tracked files under skills/core, skills/optional,
agents, and the tracked LICENSE enter an archive. Untracked and ignored files
are never enumerated, symlinks that resolve outside the approved roots abort,
and a missing tracked input aborts instead of narrowing the archive. Archives
are built in a temporary staging directory and copied to --out only after every
archive and the checksum file succeeded.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "dist" / "release"
ALLOWED_ROOTS = {("skills", "core"), ("skills", "optional")}
AGENTS_ROOT = "agents"
ALLOWED_ROOT_FILES = {"LICENSE"}
SKIP_PARTS = {"__pycache__", ".pytest_cache"}

CORE_ZIP = "agent-foundry-core-skills.zip"
OPTIONAL_ZIP = "agent-foundry-optional-skills.zip"
AGENTS_ZIP = "agent-foundry-agents.zip"


def _git(*args: str) -> bytes:
    try:
        result = subprocess.run(
            ["git", "-C", str(ROOT), *args],
            capture_output=True, check=False,
        )
    except OSError as exc:
        raise SystemExit(
            f"release packaging aborted: cannot run git: {exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise SystemExit(
            f"release packaging aborted: git {' '.join(args)} failed: {detail}")
    return result.stdout


def _allowed_target(rel: Path) -> bool:
    if rel.as_posix() in ALLOWED_ROOT_FILES:
        return True
    parts = rel.parts
    if parts and parts[0] == AGENTS_ROOT:
        return len(parts) >= 3
    return len(parts) >= 4 and (parts[0], parts[1]) in ALLOWED_ROOTS


def tracked_inputs() -> list[Path]:
    """Tracked files that belong in the release archives. Fails closed."""
    if _git("rev-parse", "--is-inside-work-tree").strip() != b"true":
        raise SystemExit(f"release packaging aborted: {ROOT} is not a Git worktree")
    top = Path(_git("rev-parse", "--show-toplevel")
               .decode("utf-8", "replace").strip()).resolve()
    root_real = ROOT.resolve()
    if top != root_real:
        raise SystemExit(
            f"release packaging aborted: expected Git root {root_real}, found {top}")

    pathspecs = sorted("/".join(pair) for pair in ALLOWED_ROOTS)
    pathspecs.append(AGENTS_ROOT)
    pathspecs.extend(sorted(ALLOWED_ROOT_FILES))
    raw = _git("ls-files", "-z", "--", *pathspecs)

    paths: list[Path] = []
    for entry in raw.split(b"\0"):
        if not entry:
            continue
        rel = Path(entry.decode("utf-8", "surrogateescape"))
        parts = rel.parts
        if rel.is_absolute() or not parts or any(p in (".", "..") for p in parts):
            raise SystemExit(
                f"release packaging aborted: unsafe tracked path: {rel.as_posix()}")
        if any(part in SKIP_PARTS for part in parts) or rel.suffix == ".pyc":
            raise SystemExit(
                "release packaging aborted: tracked cache file in release "
                f"inputs: {rel.as_posix()}")
        in_roots = len(parts) >= 2 and (parts[0], parts[1]) in ALLOWED_ROOTS
        in_agents = len(parts) >= 2 and parts[0] == AGENTS_ROOT
        in_files = len(parts) == 1 and parts[0] in ALLOWED_ROOT_FILES
        if not (in_roots or in_agents or in_files):
            raise SystemExit(
                f"release packaging aborted: tracked path outside the approved "
                f"release roots: {rel.as_posix()}")

        full = ROOT / rel
        resolved = full.resolve()
        try:
            target_rel = Path(resolved).relative_to(root_real)
        except ValueError as exc:
            raise SystemExit(
                f"release packaging aborted: {rel.as_posix()} resolves outside "
                f"the repository ({resolved})") from exc
        # Check the resolved target, not just leaf symlinks: a directory
        # junction is not reported by Path.is_symlink() on Windows, and it
        # can redirect an allowed path outside the release roots.
        if not _allowed_target(target_rel):
            raise SystemExit(
                f"release packaging aborted: {rel.as_posix()} resolves to "
                f"content outside the release roots ({target_rel.as_posix()})")
        if not full.is_file():
            raise SystemExit(
                "release packaging aborted: tracked release input is missing "
                f"from the worktree: {rel.as_posix()}")
        paths.append(full)
    return paths


def collect(paths: list[Path]):
    """Group tracked inputs by archive. Returns (groups, license_path)."""
    groups: dict[str, dict[str, list[tuple[str, Path]]]] = {
        CORE_ZIP: {},
        OPTIONAL_ZIP: {},
        AGENTS_ZIP: {},
    }
    license_path: Path | None = None
    for path in paths:
        rel = path.relative_to(ROOT)
        parts = rel.parts
        if rel.as_posix() in ALLOWED_ROOT_FILES:
            license_path = path
            continue
        if parts[0] == AGENTS_ROOT:
            if len(parts) < 3:
                raise SystemExit(
                    "release packaging aborted: agent input is not inside an "
                    f"agent folder: {rel.as_posix()}")
            group = parts[1]
            arcname = "/".join((group, *parts[2:]))
            groups[AGENTS_ZIP].setdefault(group, []).append((arcname, path))
            continue
        if len(parts) < 4:
            raise SystemExit(
                "release packaging aborted: skill input is not inside a skill "
                f"folder: {rel.as_posix()}")
        archive = CORE_ZIP if parts[1] == "core" else OPTIONAL_ZIP
        group = parts[2]
        arcname = "/".join((group, *parts[3:]))
        groups[archive].setdefault(group, []).append((arcname, path))

    if license_path is None:
        raise SystemExit(
            "release packaging aborted: LICENSE is not tracked; release "
            "archives require it")

    for archive, required in ((CORE_ZIP, "SKILL.md"),
                              (OPTIONAL_ZIP, "SKILL.md"),
                              (AGENTS_ZIP, "AGENT.md")):
        for group, entries in groups[archive].items():
            if not any(arc.split("/")[-1] == required for arc, _ in entries):
                raise SystemExit(
                    f"release packaging aborted: {archive} group {group!r} has "
                    f"no tracked {required}")
    return groups, license_path


def write_zip(path: Path, groups: dict[str, list[tuple[str, Path]]],
              license_path: Path) -> int:
    seen: set[str] = set()
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for group in sorted(groups):
            for arcname, source in sorted(groups[group], key=lambda item: item[0]):
                key = arcname.lower()
                if key in seen:
                    raise SystemExit(
                        f"release packaging aborted: duplicate archive entry "
                        f"{arcname!r} in {path.name}")
                seen.add(key)
                zf.write(source, arcname)
        zf.write(license_path, "LICENSE")
    if not groups:
        raise SystemExit(f"release packaging aborted: no entries found for {path.name}")
    return len(groups)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    out = args.out.expanduser()
    if out.is_symlink():
        raise SystemExit(
            f"release packaging aborted: output path is a symlink: {out}")

    groups, license_path = collect(tracked_inputs())
    targets = [
        (CORE_ZIP, groups[CORE_ZIP]),
        (OPTIONAL_ZIP, groups[OPTIONAL_ZIP]),
        (AGENTS_ZIP, groups[AGENTS_ZIP]),
    ]

    with tempfile.TemporaryDirectory(prefix="af-release-") as tmp:
        stage = Path(tmp)
        sums: list[str] = []
        results: list[tuple[str, int, int]] = []
        for name, archive_groups in targets:
            staged = stage / name
            count = write_zip(staged, archive_groups, license_path)
            sums.append(f"{sha256(staged)}  {name}")
            results.append((name, count, staged.stat().st_size))

        (stage / "SHA256SUMS").write_text(
            "\n".join(sums) + "\n", encoding="utf-8")

        out.mkdir(parents=True, exist_ok=True)
        for staged in sorted(stage.iterdir()):
            target = out / staged.name
            if target.is_symlink():
                raise SystemExit(
                    "release packaging aborted: refusing to write through "
                    f"symlink {target}")
            shutil.copy2(staged, target)

    for name, count, size in results:
        print(f"{name}: {count} entries, {size} bytes")
    print(f"SHA256SUMS: {out / 'SHA256SUMS'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
