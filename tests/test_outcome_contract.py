"""N08 outcome contract: daemon status map, CLI exit codes, config truth.

The table tests pin the contract from agent_foundry.errors so a new failure
kind cannot ship without a status, an exit code, and a retryable flag. The
daemon tests drive real FastAPI routes through TestClient; the CLI tests fake
the daemon HTTP response and assert the process exit code.
"""

from __future__ import annotations

import dataclasses
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner

from agent_foundry import errors
from agent_foundry.cli import cli
from agent_foundry.config import Config
from agent_foundry.indexer import build_index, write_index

ROOT = Path(__file__).resolve().parent.parent
AUTH = {"Authorization": "Bearer test-token"}


class FailureMapTests(unittest.TestCase):
    def test_every_failure_kind_has_exit_code_and_status(self):
        for kind, status in errors.FAILURE_STATUS.items():
            self.assertIn(kind, errors.FAILURE_EXIT_CODES, kind)
            self.assertTrue(400 <= status <= 599, kind)
            self.assertIn(status, (400, 401, 403, 404, 409, 422, 500, 502, 503, 504), kind)

    def test_exit_codes_are_documented(self):
        for kind, code in errors.FAILURE_EXIT_CODES.items():
            self.assertIn(code, errors.EXIT_CODE_TABLE, kind)
            self.assertTrue(1 <= code <= 10, kind)

    def test_unknown_kind_is_internal(self):
        self.assertEqual(errors.status_for("no-such-kind"), 500)
        self.assertEqual(errors.exit_code_for("no-such-kind"), 1)
        self.assertEqual(errors.status_for(None), 500)

    def test_status_fallback_for_http_only_clients(self):
        self.assertEqual(errors.exit_code_for(status=404), 4)
        self.assertEqual(errors.exit_code_for(status=502), 7)
        self.assertEqual(errors.exit_code_for(status=418), 6)
        self.assertEqual(errors.exit_code_for(status=599), 9)
        self.assertEqual(errors.kind_for_status(403), "policy")

    def test_retryable_kinds(self):
        for kind in ("provider", "timeout", "overloaded"):
            self.assertTrue(errors.retryable_for(kind), kind)
        for kind in ("policy", "budget", "unknown_skill", "attest"):
            self.assertFalse(errors.retryable_for(kind), kind)


def _setup_daemon(test: unittest.TestCase, *, build_content: bool = True, **core):
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    base = Path(tmp.name)
    index_path = base / "index.json"
    if build_content:
        source = ROOT / "skills"
        write_index(build_index(source), index_path)
    token = base / "daemon.token"
    token.write_text("test-token\n", encoding="utf-8")
    skills_dir = base / "skills"
    if not build_content:
        empty = base / "empty-skills"
        empty.mkdir(exist_ok=True)
        skills_dir = empty
        write_index(build_index(empty), index_path)
    cfg_core = dataclasses.replace(
        Config().core,
        index_path=str(index_path),
        skills_dir=str(skills_dir),
        daemon_trusted_hosts=["testserver"],
        daemon_token_path=str(token),
        **core,
    )
    cfg = dataclasses.replace(Config(), core=cfg_core)
    db_patch = patch("agent_foundry.daemon.LOG_DB_PATH", base / "log.db")
    db_patch.start()
    test.addCleanup(db_patch.stop)
    from fastapi.testclient import TestClient

    from agent_foundry.daemon import create_app

    return TestClient(create_app(cfg)), cfg


class DaemonContractTests(unittest.TestCase):
    def test_unknown_skill_maps_to_404_with_envelope(self):
        client, _cfg = _setup_daemon(self)
        response = client.post(
            "/execute",
            json={"skill_id": "definitely-not-a-skill", "prompt": "x"},
            headers=AUTH,
        )
        self.assertEqual(response.status_code, 404)
        body = response.json()
        self.assertFalse(body["success"])
        self.assertEqual(body["failure_kind"], "unknown_skill")
        self.assertFalse(body["retryable"])
        self.assertTrue(body["request_id"])
        self.assertEqual(response.headers["x-request-id"], body["request_id"])

    def test_missing_index_maps_to_409(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        token = base / "daemon.token"
        token.write_text("test-token\n", encoding="utf-8")
        core = dataclasses.replace(
            Config().core,
            index_path=str(base / "missing-index.json"),
            daemon_trusted_hosts=["testserver"],
            daemon_token_path=str(token),
        )
        cfg = dataclasses.replace(Config(), core=core)
        from fastapi.testclient import TestClient

        from agent_foundry.daemon import create_app

        with patch("agent_foundry.daemon.LOG_DB_PATH", base / "log.db"):
            client = TestClient(create_app(cfg))
            response = client.post(
                "/execute", json={"skill_id": "api-design", "prompt": "x"}, headers=AUTH
            )
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["failure_kind"], "index_missing")

    def test_plan_refuses_fallback_only_content(self):
        client, _cfg = _setup_daemon(self, build_content=False)
        response = client.post("/plan", json={"prompt": "design an API"}, headers=AUTH)
        self.assertEqual(response.status_code, 409)
        body = response.json()
        self.assertEqual(body["failure_kind"], "content_missing")
        self.assertIn("agent-foundry-install", body["error"])

    def test_validation_error_is_enveloped(self):
        client, _cfg = _setup_daemon(self)
        response = client.post("/plan", json={"max_results": 3}, headers=AUTH)
        self.assertEqual(response.status_code, 422)
        body = response.json()
        self.assertEqual(body["failure_kind"], "invalid_request")
        self.assertTrue(body["request_id"])

    def test_success_carries_request_id_and_no_failure_kind(self):
        client, _cfg = _setup_daemon(self)
        response = client.post(
            "/plan", json={"prompt": "design a REST API for payments"}, headers=AUTH
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["request_id"])
        self.assertIsNone(body.get("failure_kind"))
        self.assertGreaterEqual(body["total_available"], 1)

    def test_unauthenticated_request_is_enveloped(self):
        client, _cfg = _setup_daemon(self)
        response = client.get("/stats")
        self.assertEqual(response.status_code, 401)
        body = response.json()
        self.assertEqual(body["failure_kind"], "unauthorized")
        self.assertIn("X-Request-Id", response.headers)

    def test_max_concurrency_returns_503_with_retry_after(self):
        from agent_foundry.models import ExecuteResponse

        entered = threading.Event()
        release = threading.Event()

        def blocking(*_args, **_kwargs):
            entered.set()
            self.assertTrue(release.wait(10))
            return ExecuteResponse(skill_id="api-design", output="ok")

        client, _cfg = _setup_daemon(self, daemon_max_concurrency=1)
        from fastapi.testclient import TestClient

        # A second client gets its own portal so the first request can stay
        # blocked while the second one is dispatched.
        other = TestClient(client.app)
        result: dict = {}

        def first_request():
            result["response"] = client.post(
                "/execute",
                json={"skill_id": "api-design", "prompt": "x"},
                headers=AUTH,
            )

        with patch("agent_foundry.daemon.executor_run", side_effect=blocking):
            worker = threading.Thread(target=first_request)
            worker.start()
            self.assertTrue(entered.wait(10))
            try:
                second = other.post(
                    "/execute",
                    json={"skill_id": "api-design", "prompt": "x"},
                    headers=AUTH,
                )
            finally:
                release.set()
                worker.join(15)
        self.assertFalse(worker.is_alive())
        self.assertEqual(second.status_code, 503)
        self.assertEqual(second.headers["retry-after"], "1")
        body = second.json()
        self.assertEqual(body["failure_kind"], "overloaded")
        self.assertTrue(body["retryable"])
        self.assertEqual(result["response"].status_code, 200)


def _duplicate_catalog(test: unittest.TestCase):
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    base = Path(tmp.name)
    skills_dir = base / "skills"
    for group in ("a", "b"):
        skill = skills_dir / group / "dup"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            "---\nname: dup\ndescription: Duplicate fixture. Use when: testing.\n---\n",
            encoding="utf-8",
        )
    token = base / "daemon.token"
    token.write_text("test-token\n", encoding="utf-8")
    core = dataclasses.replace(
        Config().core,
        index_path=str(base / "index.json"),
        skills_dir=str(skills_dir),
        daemon_trusted_hosts=["testserver"],
        daemon_token_path=str(token),
    )
    cfg = dataclasses.replace(Config(), core=core)
    db_patch = patch("agent_foundry.daemon.LOG_DB_PATH", base / "log.db")
    db_patch.start()
    test.addCleanup(db_patch.stop)
    from fastapi.testclient import TestClient

    from agent_foundry.daemon import create_app

    return TestClient(create_app(cfg))


class IndexStrictTests(unittest.TestCase):
    def test_lenient_index_reports_duplicate_as_warning(self):
        client = _duplicate_catalog(self)
        response = client.post("/index", headers=AUTH)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertGreaterEqual(body["skipped"], 1)
        self.assertTrue(any("duplicate" in warning for warning in body["warnings"]))

    def test_strict_index_refuses_duplicate_over_http(self):
        client = _duplicate_catalog(self)
        response = client.post("/index?strict=true", headers=AUTH)
        self.assertEqual(response.status_code, 422)
        body = response.json()
        self.assertEqual(body["failure_kind"], "invalid_request")
        self.assertIn("duplicate", body["error"])
        self.assertTrue(body["request_id"])
        self.assertFalse(body["retryable"])


class _FakeResponse:
    def __init__(self, status_code: int, body: dict | None = None):
        self.status_code = status_code
        self._body = body or {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


def _invoke_with_response(test, response, args):
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    config_path = Path(tmp.name) / "config.toml"
    config_path.write_text("[core]\n", encoding="utf-8")
    runner = CliRunner()
    with (
        patch(
            "agent_foundry.cli._daemon_identity",
            return_value={"service": "agent-foundry", "skills_indexed": 41},
        ),
        patch("httpx.post", return_value=response),
        patch("httpx.get", return_value=response),
    ):
        return runner.invoke(cli, ["--config", str(config_path), *args], catch_exceptions=True)


class CliExitCodeTests(unittest.TestCase):
    TABLE = (
        (400, "invalid_request", 6),
        (401, "unauthorized", 10),
        (403, "policy", 3),
        (404, "unknown_skill", 4),
        (409, "budget", 5),
        (422, "schema", 6),
        (502, "provider", 7),
        (503, "overloaded", 5),
        (504, "timeout", 8),
        (500, "internal", 9),
    )

    def test_http_status_maps_to_exit_code(self):
        for status, kind, expected in self.TABLE:
            response = _FakeResponse(
                status,
                {"failure_kind": kind, "error": f"{kind} failed", "retryable": False},
            )
            result = _invoke_with_response(self, response, ["plan", "x"])
            self.assertEqual(result.exit_code, expected, kind)
            self.assertIn(kind, result.output)

    def test_legacy_200_success_false_is_not_success(self):
        response = _FakeResponse(
            200,
            {"failure_kind": "provider", "error": "boom", "success": False},
        )
        result = _invoke_with_response(self, response, ["plan", "x"])
        self.assertEqual(result.exit_code, 7)
        self.assertIn("provider", result.output)

    def test_successful_response_exits_zero(self):
        response = _FakeResponse(200, {"prompt": "x", "results": [], "total_available": 41})
        result = _invoke_with_response(self, response, ["plan", "x"])
        self.assertEqual(result.exit_code, 0)

    def test_doctor_json_fails_closed_on_malformed_config(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        bad = Path(tmp.name) / "config.toml"
        bad.write_text("[core\nskills_dir = 1\n", encoding="utf-8")
        runner = CliRunner()
        with patch.dict(os.environ, {"AGENT_FOUNDRY_STRICT_CONFIG": "1"}):
            result = runner.invoke(
                cli, ["--config", str(bad), "doctor", "--json"], catch_exceptions=True
            )
        self.assertEqual(result.exit_code, 1, result.output)
        report = json.loads(result.output)
        self.assertFalse(report["ok"])
        config_check = next(check for check in report["checks"] if check["name"] == "config")
        self.assertEqual(config_check["status"], "fail")

    def test_other_commands_fail_closed_on_malformed_strict_config(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        bad = Path(tmp.name) / "config.toml"
        bad.write_text("not toml at all", encoding="utf-8")
        runner = CliRunner()
        with patch.dict(os.environ, {"AGENT_FOUNDRY_STRICT_CONFIG": "1"}):
            result = runner.invoke(cli, ["--config", str(bad), "status"], catch_exceptions=True)
        self.assertNotEqual(result.exit_code, 0)
        self.assertNotIn("Traceback", result.output)

    def test_prune_uses_retention_days_default(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        config_path = Path(tmp.name) / "config.toml"
        config_path.write_text("[core]\nretention_days = 7\n", encoding="utf-8")
        runner = CliRunner()
        result = runner.invoke(
            cli,
            ["--config", str(config_path), "prune", "--dry-run", "--json"],
            catch_exceptions=True,
        )
        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.output)
        self.assertEqual(payload["older_than_days"], 7)
        self.assertTrue(payload["dry_run"])

    def test_prune_requires_window_when_retention_is_zero(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        config_path = Path(tmp.name) / "config.toml"
        config_path.write_text("[core]\nretention_days = 0\n", encoding="utf-8")
        runner = CliRunner()
        result = runner.invoke(
            cli,
            ["--config", str(config_path), "prune", "--dry-run"],
            catch_exceptions=True,
        )
        self.assertEqual(result.exit_code, 2)
        self.assertIn("retention_days", result.output)


class JsonSurfaceTests(unittest.TestCase):
    def test_index_json_reports_real_skill_count(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        config_path = base / "config.toml"
        config_path.write_text(
            "[core]\n"
            f'skills_dir = "{str(ROOT / "skills").replace(chr(92), "/")}"\n'
            f'index_path = "{str(base / "index.json").replace(chr(92), "/")}"\n',
            encoding="utf-8",
        )
        result = CliRunner().invoke(cli, ["--config", str(config_path), "index", "--json"])
        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.output)
        self.assertGreaterEqual(payload["real_skills"], 40)
        self.assertFalse(payload["fallback_only"])

    def test_instincts_json_is_machine_readable(self):
        result = CliRunner().invoke(cli, ["instincts", "--json"])
        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.output)
        self.assertIn("instincts", payload)
        self.assertIn("count", payload)

    def test_session_json_passes_json_through(self):
        session = {"id": 3, "skill_id": "api-design", "status": "completed"}
        with patch("agent_foundry.cli._call_or_daemon", return_value=session) as call:
            result = CliRunner().invoke(cli, ["session", "3", "--json"])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(json.loads(result.output), session)
        call.assert_called_once()


class ConfigTruthTests(unittest.TestCase):
    def test_strict_env_fails_closed_on_malformed_toml(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        bad = Path(tmp.name) / "config.toml"
        bad.write_text("[core\n", encoding="utf-8")
        with (
            patch.dict(os.environ, {"AGENT_FOUNDRY_STRICT_CONFIG": "1"}),
            self.assertRaises(ValueError),
        ):
            Config.load(bad)

    def test_permissive_load_warns_and_uses_defaults(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        bad = Path(tmp.name) / "config.toml"
        bad.write_text("[core\n", encoding="utf-8")
        with patch.dict(os.environ, {"AGENT_FOUNDRY_STRICT_CONFIG": ""}):
            cfg = Config.load(bad)
        self.assertEqual(cfg.config_path, bad)
        self.assertEqual(cfg.core.daemon_max_concurrency, Config().core.daemon_max_concurrency)

    def test_daemon_max_concurrency_is_positive(self):
        from agent_foundry.config import DEFAULT_CONFIG

        try:
            import tomllib
        except ModuleNotFoundError:  # pragma: no cover - Python 3.10
            import tomli as tomllib

        data = tomllib.loads(DEFAULT_CONFIG)
        self.assertGreaterEqual(data["core"]["daemon_max_concurrency"], 1)


if __name__ == "__main__":
    unittest.main()
