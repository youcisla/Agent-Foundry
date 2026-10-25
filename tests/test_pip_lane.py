"""N28: the pip lane is content-free and says so loudly.

Builds the real wheel, extracts it (equivalent to an installed site tree since
dependencies come from this interpreter), points HOME at a throwaway
directory, then runs the installed CLI. The runtime must warn on init, report
content missing in doctor, and refuse /plan with the failure envelope and the
exact installer command.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALL_COMMAND = "npx --yes --package @youcisla/agent-foundry agent-foundry-install"

_SHIM = """
import os
import tempfile

_orig = tempfile.mkdtemp


def _safe(suffix=None, prefix=None, dir=None):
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
    raise FileExistsError("could not create unique temp directory")


tempfile.mkdtemp = _safe
"""


def _child_env(home: Path, workdir: Path, site: Path | None = None) -> dict:
    temp = workdir / "buildtmp"
    temp.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update(
        {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "TMP": str(temp),
            "TEMP": str(temp),
            "TMPDIR": str(temp),
            "AGENT_FOUNDRY_TMP": str(temp),
            "PYTHONIOENCODING": "utf-8",
        }
    )
    if site is not None:
        env["PYTHONPATH"] = str(site)
    else:
        env.pop("PYTHONPATH", None)
    return env


class PipLaneTests(unittest.TestCase):
    wheel: Path | None = None
    skip_reason: str | None = None

    @classmethod
    def setUpClass(cls):
        cls.workdir = Path(tempfile.mkdtemp(prefix="af-pip-lane-"))
        shim_dir = cls.workdir / "shim"
        shim_dir.mkdir()
        (shim_dir / "sitecustomize.py").write_text(_SHIM, encoding="utf-8")
        out_dir = cls.workdir / "wheel"
        out_dir.mkdir()
        env = _child_env(cls.workdir / "home-build", cls.workdir)
        env["PYTHONPATH"] = str(shim_dir)
        commands = [
            [
                sys.executable,
                "-m",
                "build",
                "--wheel",
                "--no-isolation",
                "-o",
                str(out_dir),
            ],
            # Fallback for environments without the build frontend: call the
            # setuptools backend directly. The result is the same wheel.
            [
                sys.executable,
                "-c",
                f"import setuptools.build_meta as backend;backend.build_wheel({str(out_dir)!r})",
            ],
        ]
        last = None
        for command in commands:
            try:
                result = subprocess.run(
                    command,
                    cwd=ROOT,
                    env=env,
                    capture_output=True,
                    check=False,
                    text=True,
                    timeout=300,
                )
            except (OSError, subprocess.SubprocessError) as exc:  # pragma: no cover
                last = None
                cls.skip_reason = f"wheel build unavailable: {exc}"
                continue
            last = result
            wheels = sorted(out_dir.glob("*.whl"))
            if result.returncode == 0 and wheels:
                cls.wheel = wheels[0]
                return
        detail = (last.stderr or last.stdout)[-500:] if last else "no build tooling"
        cls.skip_reason = "wheel build failed: " + detail

    def setUp(self):
        if self.wheel is None:
            self.skipTest(self.skip_reason or "wheel build unavailable")

    def _extract(self) -> tuple[Path, Path]:
        home = Path(tempfile.mkdtemp(prefix="af-pip-home-", dir=str(self.workdir)))
        site = Path(tempfile.mkdtemp(prefix="af-pip-site-", dir=str(self.workdir)))
        with zipfile.ZipFile(self.wheel) as archive:
            archive.extractall(site)
        return home, site

    def test_wheel_is_runtime_only(self):
        with zipfile.ZipFile(self.wheel) as archive:
            names = archive.namelist()
        self.assertTrue(any(name.startswith("agent_foundry/") for name in names))
        self.assertIn("agent_foundry/py.typed", names)
        self.assertFalse(any(name.startswith("skills/") for name in names))
        self.assertFalse(any(name.startswith("web/") for name in names))
        self.assertFalse(any(name.startswith("tests/") for name in names))
        self.assertFalse(any("SKILL.md" in name for name in names))

    def test_init_and_doctor_report_content_missing_loudly(self):
        home, site = self._extract()
        env = _child_env(home, self.workdir, site)
        init = subprocess.run(
            [sys.executable, "-m", "agent_foundry.cli", "init"],
            cwd=self.workdir,
            env=env,
            capture_output=True,
            check=False,
            text=True,
            timeout=120,
        )
        self.assertEqual(init.returncode, 0, init.stderr)
        combined = init.stdout + init.stderr
        self.assertIn("0 real skills", combined)
        self.assertIn(INSTALL_COMMAND, combined)

        index_path = home / ".config" / "agent-foundry" / "skills-index.json"
        self.assertTrue(index_path.exists())
        index = json.loads(index_path.read_text(encoding="utf-8"))
        self.assertEqual(len(index["skills"]), 1)
        self.assertTrue(index["skills"][0]["is_fallback"])

        doctor = subprocess.run(
            [sys.executable, "-m", "agent_foundry.cli", "doctor", "--json"],
            cwd=self.workdir,
            env=env,
            capture_output=True,
            check=False,
            text=True,
            timeout=120,
        )
        self.assertEqual(doctor.returncode, 1, doctor.stdout + doctor.stderr)
        report = json.loads(doctor.stdout)
        self.assertFalse(report["ok"])
        content_check = next(check for check in report["checks"] if check["name"] == "content")
        self.assertEqual(content_check["status"], "fail")
        self.assertEqual(report["content"]["content_state"], "missing")
        self.assertTrue(report["content"]["fallback_only"])
        self.assertIn(INSTALL_COMMAND, content_check["detail"])

    def test_plan_refuses_content_free_runtime(self):
        home, site = self._extract()
        env = _child_env(home, self.workdir, site)
        subprocess.run(
            [sys.executable, "-m", "agent_foundry.cli", "init"],
            cwd=self.workdir,
            env=env,
            capture_output=True,
            check=True,
            text=True,
            timeout=120,
        )
        script = (
            "import dataclasses, json\n"
            "from pathlib import Path\n"
            "import agent_foundry\n"
            "from agent_foundry.config import Config\n"
            "from agent_foundry.daemon import create_app\n"
            "from agent_foundry.local_auth import ensure_token\n"
            "from fastapi.testclient import TestClient\n"
            "cfg = Config.load()\n"
            "ensure_token(cfg)\n"
            "token = Path(cfg.core.daemon_token_path).expanduser().read_text().strip()\n"
            "cfg = dataclasses.replace(cfg, core=dataclasses.replace("
            "cfg.core, daemon_trusted_hosts=['testserver']))\n"
            "client = TestClient(create_app(cfg))\n"
            "response = client.post('/plan', json={'prompt': 'design an API'}, "
            "headers={'Authorization': 'Bearer ' + token})\n"
            "print(json.dumps({'module': agent_foundry.__file__, "
            "'status': response.status_code, 'body': response.json()}))\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=self.workdir,
            env=env,
            capture_output=True,
            check=False,
            text=True,
            timeout=180,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertIn(str(site), payload["module"])
        self.assertEqual(payload["status"], 409)
        body = payload["body"]
        self.assertEqual(body["failure_kind"], "content_missing")
        self.assertFalse(body["success"])
        self.assertIn(INSTALL_COMMAND, body["error"])
        self.assertTrue(body["request_id"])


if __name__ == "__main__":
    unittest.main()
