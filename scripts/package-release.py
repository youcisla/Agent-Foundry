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
import os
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
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise SystemExit(f"release packaging aborted: cannot run git: {exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise SystemExit(f"release packaging aborted: git {' '.join(args)} failed: {detail}")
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
    top = Path(_git("rev-parse", "--show-toplevel").decode("utf-8", "replace").strip()).resolve()
    root_real = ROOT.resolve()
    if top != root_real:
        raise SystemExit(f"release packaging aborted: expected Git root {root_real}, found {top}")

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
            raise SystemExit(f"release packaging aborted: unsafe tracked path: {rel.as_posix()}")
        if any(part in SKIP_PARTS for part in parts) or rel.suffix == ".pyc":
            raise SystemExit(
                f"release packaging aborted: tracked cache file in release inputs: {rel.as_posix()}"
            )
        in_roots = len(parts) >= 2 and (parts[0], parts[1]) in ALLOWED_ROOTS
        in_agents = len(parts) >= 2 and parts[0] == AGENTS_ROOT
        in_files = len(parts) == 1 and parts[0] in ALLOWED_ROOT_FILES
        if not (in_roots or in_agents or in_files):
            raise SystemExit(
                f"release packaging aborted: tracked path outside the approved "
                f"release roots: {rel.as_posix()}"
            )

        full = ROOT / rel
        resolved = full.resolve()
        try:
            target_rel = Path(resolved).relative_to(root_real)
        except ValueError as exc:
            raise SystemExit(
                f"release packaging aborted: {rel.as_posix()} resolves outside "
                f"the repository ({resolved})"
            ) from exc
        # Check the resolved target, not just leaf symlinks: a directory
        # junction is not reported by Path.is_symlink() on Windows, and it
        # can redirect an allowed path outside the release roots.
        if not _allowed_target(target_rel):
            raise SystemExit(
                f"release packaging aborted: {rel.as_posix()} resolves to "
                f"content outside the release roots ({target_rel.as_posix()})"
            )
        if not full.is_file():
            raise SystemExit(
                "release packaging aborted: tracked release input is missing "
                f"from the worktree: {rel.as_posix()}"
            )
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
                    f"agent folder: {rel.as_posix()}"
                )
            group = parts[1]
            arcname = "/".join((group, *parts[2:]))
            groups[AGENTS_ZIP].setdefault(group, []).append((arcname, path))
            continue
        if len(parts) < 4:
            raise SystemExit(
                "release packaging aborted: skill input is not inside a skill "
                f"folder: {rel.as_posix()}"
            )
        archive = CORE_ZIP if parts[1] == "core" else OPTIONAL_ZIP
        group = parts[2]
        arcname = "/".join((group, *parts[3:]))
        groups[archive].setdefault(group, []).append((arcname, path))

    if license_path is None:
        raise SystemExit(
            "release packaging aborted: LICENSE is not tracked; release archives require it"
        )

    for archive, required in (
        (CORE_ZIP, "SKILL.md"),
        (OPTIONAL_ZIP, "SKILL.md"),
        (AGENTS_ZIP, "AGENT.md"),
    ):
        for group, entries in groups[archive].items():
            if not any(arc.split("/")[-1] == required for arc, _ in entries):
                raise SystemExit(
                    f"release packaging aborted: {archive} group {group!r} has "
                    f"no tracked {required}"
                )
    return groups, license_path


def _archive_epoch() -> tuple[int, int, int, int, int, int]:
    """Fixed timestamp for reproducible archives.

    SOURCE_DATE_EPOCH wins; otherwise the commit time of HEAD is used so two
    builds of the same revision produce identical bytes. Entry mtimes from the
    worktree are never used.
    """
    explicit = os.environ.get("SOURCE_DATE_EPOCH")
    if explicit:
        seconds = int(explicit)
    else:
        raw = _git("log", "-1", "--format=%ct").decode("ascii", "replace").strip()
        seconds = int(raw)
    import time

    return time.gmtime(seconds)[:6]


def write_zip(
    path: Path,
    groups: dict[str, list[tuple[str, Path]]],
    license_path: Path,
    epoch: tuple[int, int, int, int, int, int],
) -> int:
    seen: set[str] = set()

    def add(zf: zipfile.ZipFile, arcname: str, source: Path) -> None:
        key = arcname.lower()
        if key in seen:
            raise SystemExit(
                f"release packaging aborted: duplicate archive entry {arcname!r} in {path.name}"
            )
        seen.add(key)
        info = zipfile.ZipInfo(arcname, date_time=epoch)
        info.compress_type = zipfile.ZIP_DEFLATED
        info.create_system = 3  # Unix, independent of the build host
        info.external_attr = (0o100644 & 0xFFFF) << 16
        zf.writestr(info, source.read_bytes(), compresslevel=9)

    with zipfile.ZipFile(path, "w") as zf:
        for group in sorted(groups):
            for arcname, source in sorted(groups[group], key=lambda item: item[0]):
                add(zf, arcname, source)
        add(zf, "LICENSE", license_path)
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
    parser.add_argument(
        "--artifacts",
        nargs="*",
        type=Path,
        default=[],
        help="extra built files (wheel, sdist, SBOM) to include in the release "
        "assets and checksums",
    )
    args = parser.parse_args()

    out = args.out.expanduser()
    if out.is_symlink():
        raise SystemExit(f"release packaging aborted: output path is a symlink: {out}")

    groups, license_path = collect(tracked_inputs())
    targets = [
        (CORE_ZIP, groups[CORE_ZIP]),
        (OPTIONAL_ZIP, groups[OPTIONAL_ZIP]),
        (AGENTS_ZIP, groups[AGENTS_ZIP]),
    ]
    extras: list[Path] = []
    for raw in args.artifacts:
        artifact = raw.expanduser()
        if not artifact.is_file():
            raise SystemExit(f"release packaging aborted: artifact does not exist: {artifact}")
        extras.append(artifact)

    epoch = _archive_epoch()

    with tempfile.TemporaryDirectory(prefix="af-release-") as tmp:
        stage = Path(tmp)
        results: list[tuple[str, int, int]] = []
        for name, archive_groups in targets:
            staged = stage / name
            count = write_zip(staged, archive_groups, license_path, epoch)
            results.append((name, count, staged.stat().st_size))
        for artifact in extras:
            shutil.copy2(artifact, stage / artifact.name)

        sums: list[str] = []
        for staged in sorted(stage.iterdir()):
            if staged.name == "SHA256SUMS":
                continue
            sums.append(f"{sha256(staged)}  {staged.name}")
        (stage / "SHA256SUMS").write_text("\n".join(sums) + "\n", encoding="utf-8")

        out.mkdir(parents=True, exist_ok=True)
        published = {staged.name for staged in stage.iterdir()}
        for existing in out.iterdir():
            if existing.name in published and existing.is_file():
                existing.unlink()
        for staged in sorted(stage.iterdir()):
            target = out / staged.name
            if target.is_symlink():
                raise SystemExit(
                    f"release packaging aborted: refusing to write through symlink {target}"
                )
            shutil.copy2(staged, target)

    for name, count, size in results:
        print(f"{name}: {count} entries, {size} bytes")
    for artifact in extras:
        print(f"extra: {artifact.name} ({artifact.stat().st_size} bytes)")
    print(f"SHA256SUMS: {out / 'SHA256SUMS'} ({len(extras) + len(results)} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
