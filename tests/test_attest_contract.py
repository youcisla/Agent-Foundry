"""T13: verification is read-only and enforces containment."""
import json
import tempfile
import unittest
from pathlib import Path

from agent_foundry.attest import (
    MANIFEST_NAME,
    attest_root,
    load_or_create_key,
    sign_manifest,
    verify_manifest,
)


def _root(base: Path) -> Path:
    root = base / "skills"
    for name in ("skill-a", "skill-b"):
        folder = root / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: test\n---\nbody\n",
            encoding="utf-8",
        )
    return root


class AttestationContractTests(unittest.TestCase):
    def test_verify_creates_no_files(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            root = _root(base)
            attest_root(root, root / MANIFEST_NAME, base / "key")
            before = sorted(p.relative_to(base).as_posix()
                            for p in base.rglob("*"))
            verify_manifest(root / MANIFEST_NAME, base / "key", root=root)
            after = sorted(p.relative_to(base).as_posix()
                           for p in base.rglob("*"))
            self.assertEqual(before, after)

    def test_missing_key_fails_without_creating_one(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            root = _root(base)
            attest_root(root, root / MANIFEST_NAME, base / "key")
            (base / "key").unlink()
            result = verify_manifest(root / MANIFEST_NAME, base / "key", root=root)
            self.assertFalse(result.ok)
            self.assertFalse((base / "key").exists())
            self.assertTrue(any("not found" in e for e in result.errors))

    def test_entry_path_traversal_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            root = _root(base)
            key = load_or_create_key(base / "key")
            manifest = {
                "manifest_version": 2,
                "entries": [{"name": "../escape", "sha256": "x"}],
            }
            manifest["signature"] = sign_manifest(manifest, key)
            path = root / MANIFEST_NAME
            path.write_text(json.dumps(manifest), encoding="utf-8")
            result = verify_manifest(path, base / "key", root=root)
            self.assertFalse(result.ok)
            self.assertTrue(any("invalid" in e or "escapes" in e
                                for e in result.errors))

    def test_duplicate_entry_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            root = _root(base)
            key = load_or_create_key(base / "key")
            manifest = {
                "manifest_version": 2,
                "entries": [
                    {"name": "skill-a", "sha256": "a"},
                    {"name": "skill-a", "sha256": "b"},
                ],
            }
            manifest["signature"] = sign_manifest(manifest, key)
            path = root / MANIFEST_NAME
            path.write_text(json.dumps(manifest), encoding="utf-8")
            result = verify_manifest(path, base / "key", root=root)
            self.assertFalse(result.ok)
            self.assertTrue(any("duplicate" in e for e in result.errors))


if __name__ == "__main__":
    unittest.main()
