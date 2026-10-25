"""N13: MCP operability - structured output, resources, progress, cancellation."""

from __future__ import annotations

import dataclasses
import json
import queue
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import jsonschema

from agent_foundry.config import Config
from agent_foundry.indexer import build_index, write_index
from agent_foundry.mcp_server import (
    CANCELLED_CODE,
    OUTPUT_SCHEMAS,
    QUEUE_SIZE,
    TOOLS,
    WORKER_COUNT,
    McpServer,
    _serve,
)
from agent_foundry.models import ExecuteResponse

ROOT = Path(__file__).resolve().parent.parent


def _server(test: unittest.TestCase, *, content: bool = True):
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    base = Path(tmp.name)
    skills_dir = ROOT / "skills" if content else base / "empty-skills"
    skills_dir.mkdir(exist_ok=True)
    index_path = base / "index.json"
    write_index(build_index(skills_dir), index_path)
    core = dataclasses.replace(
        Config().core,
        index_path=str(index_path),
        skills_dir=str(skills_dir),
    )
    cfg = dataclasses.replace(Config(), core=core)
    return McpServer(cfg, db_path=base / "log.db")


def _call(server, name, arguments, *, msg_id=1, meta=None):
    params = {"name": name, "arguments": arguments}
    if meta is not None:
        params["_meta"] = meta
    return server.handle({"jsonrpc": "2.0", "id": msg_id, "method": "tools/call", "params": params})


class StructuredOutputTests(unittest.TestCase):
    def test_output_schema_is_derived_from_the_model(self):
        by_name = {tool["name"]: tool for tool in TOOLS}
        self.assertEqual(set(OUTPUT_SCHEMAS), {"plan", "execute"})
        self.assertEqual(by_name["plan"]["outputSchema"], OUTPUT_SCHEMAS["plan"])
        self.assertIn("results", by_name["plan"]["outputSchema"]["properties"])

    def test_plan_structured_content_validates(self):
        server = _server(self)
        response = _call(server, "plan", {"prompt": "design a REST API for payments"})
        result = response["result"]
        self.assertFalse(result.get("isError", False))
        payload = result["structuredContent"]
        jsonschema.validate(payload, TOOLS[0]["outputSchema"])
        self.assertEqual(json.loads(result["content"][0]["text"]), payload)

    def test_execute_structured_content_validates(self):
        server = _server(self)
        fake = ExecuteResponse(
            skill_id="api-design",
            output="answer",
            model="test-model",
            tokens_used=3,
            cost_usd=0.01,
            cost_status="reported",
        )
        with patch("agent_foundry.mcp_server.execute_skill", return_value=fake):
            response = _call(server, "execute", {"skill_id": "api-design", "prompt": "x"})
        result = response["result"]
        payload = result["structuredContent"]
        execute_schema = next(tool["outputSchema"] for tool in TOOLS if tool["name"] == "execute")
        jsonschema.validate(payload, execute_schema)
        self.assertEqual(payload["skill_id"], "api-design")

    def test_tools_without_structured_output_have_no_output_schema(self):
        for tool in TOOLS:
            if tool["name"] in ("plan", "execute"):
                continue
            self.assertNotIn("outputSchema", tool, tool["name"])


class ResourceTests(unittest.TestCase):
    def test_resources_list_real_skills(self):
        server = _server(self)
        response = server.handle({"jsonrpc": "2.0", "id": 1, "method": "resources/list"})
        resources = response["result"]["resources"]
        self.assertGreaterEqual(len(resources), 1)
        uris = [resource["uri"] for resource in resources]
        self.assertIn("skill://api-design", uris)
        self.assertNotIn("skill://generic-reasoning", uris)
        for resource in resources:
            self.assertEqual(resource["mimeType"], "text/markdown")

    def test_resource_read_returns_skill_body(self):
        server = _server(self)
        response = server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "resources/read",
                "params": {"uri": "skill://api-design"},
            }
        )
        contents = response["result"]["contents"]
        self.assertEqual(contents[0]["uri"], "skill://api-design")
        self.assertIn("name:", contents[0]["text"])

    def test_unknown_and_virtual_resources_are_not_found(self):
        server = _server(self)
        for uri in ("skill://does-not-exist", "skill://generic-reasoning", "nope"):
            response = server.handle(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "resources/read",
                    "params": {"uri": uri},
                }
            )
            self.assertIn("error", response, uri)
            self.assertEqual(response["error"]["code"], -32002, uri)


class ProgressTests(unittest.TestCase):
    def test_progress_notifications_arrive_in_order(self):
        server = _server(self)
        sent: list[dict] = []

        def emit(payload):
            sent.append(payload)

        server.set_emitter(emit)
        response = _call(
            server,
            "plan",
            {"prompt": "design a REST API for payments"},
            meta={"progressToken": "tok-1"},
        )
        self.assertIn("result", response)
        progress = [
            message for message in sent if message.get("method") == "notifications/progress"
        ]
        self.assertGreaterEqual(len(progress), 2)
        self.assertEqual(progress[0]["params"]["progressToken"], "tok-1")
        self.assertEqual(progress[0]["params"]["progress"], 0)
        self.assertEqual(progress[-1]["params"]["progress"], 2)
        self.assertEqual(progress[-1]["params"]["total"], 2)
        values = [message["params"]["progress"] for message in progress]
        self.assertEqual(values, sorted(values))

    def test_no_progress_token_means_no_notifications(self):
        server = _server(self)
        sent: list[dict] = []
        server.set_emitter(sent.append)
        _call(server, "plan", {"prompt": "design a REST API for payments"})
        self.assertEqual([m for m in sent if m.get("method") == "notifications/progress"], [])


class _FakeStdin:
    def __init__(self):
        self.lines: queue.Queue = queue.Queue()

    def push(self, payload: dict) -> None:
        self.lines.put(json.dumps(payload) + "\n")

    def close(self) -> None:
        self.lines.put(None)

    def __iter__(self):
        while True:
            line = self.lines.get()
            if line is None:
                return
            yield line


class _CapturedStdout:
    def __init__(self):
        self.buffer: list[str] = []
        self.lock = threading.Lock()
        self.condition = threading.Condition(self.lock)

    def write(self, text: str) -> None:
        if not text:
            return
        with self.condition:
            self.buffer.append(text)
            self.condition.notify_all()

    def flush(self) -> None:
        pass

    def messages(self) -> list[dict]:
        with self.condition:
            text = "".join(self.buffer)
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def wait_for(self, predicate, timeout: float = 5.0) -> dict | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            for message in self.messages():
                if predicate(message):
                    return message
            time.sleep(0.01)
        return None


class WorkerPoolTests(unittest.TestCase):
    def test_pool_is_bounded(self):
        self.assertGreaterEqual(WORKER_COUNT, 1)
        self.assertGreaterEqual(QUEUE_SIZE, WORKER_COUNT)
        self.assertLessEqual(QUEUE_SIZE, 64)

    def test_cancel_answers_immediately_and_reads_stay_responsive(self):
        server = _server(self)
        entered = threading.Event()
        release = threading.Event()

        def blocking_call(self, name, arguments):
            entered.set()
            release.wait(10)
            return {"skill_id": arguments.get("skill_id", ""), "output": "late"}

        server._tool_payload = types.MethodType(blocking_call, server)
        stdin = _FakeStdin()
        stdout = _CapturedStdout()
        thread = threading.Thread(target=_serve, args=(server, stdin, stdout), daemon=True)
        thread.start()
        try:
            stdin.push(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "execute",
                        "arguments": {"skill_id": "api-design", "prompt": "x"},
                    },
                }
            )
            self.assertTrue(entered.wait(5), "tool call never reached the worker")
            stdin.push(
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": 1},
                }
            )
            cancelled = stdout.wait_for(
                lambda message: message.get("id") == 1 and "error" in message
            )
            self.assertIsNotNone(cancelled, "no cancelled response")
            self.assertEqual(cancelled["error"]["code"], CANCELLED_CODE)
            stdin.push({"jsonrpc": "2.0", "id": 2, "method": "ping"})
            ping = stdout.wait_for(lambda message: message.get("id") == 2)
            self.assertIsNotNone(ping, "server stopped serving reads while a call ran")
            self.assertFalse(release.is_set())
        finally:
            release.set()
            stdin.close()
            thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        id_ones = [message for message in stdout.messages() if message.get("id") == 1]
        self.assertEqual(len(id_ones), 1, "cancelled request was answered twice")


class ContentStateTests(unittest.TestCase):
    def test_runtime_status_reports_missing_content(self):
        server = _server(self, content=False)
        response = _call(server, "runtime_status", {})
        payload = json.loads(response["result"]["content"][0]["text"])
        self.assertEqual(payload["content_state"], "missing")
        self.assertTrue(payload["fallback_only"])
        self.assertEqual(payload["real_skill_count"], 0)
        self.assertIn("agent-foundry-install", payload["install_command"])

    def test_plan_refuses_content_free_runtime(self):
        server = _server(self, content=False)
        response = _call(server, "plan", {"prompt": "design an API"})
        result = response["result"]
        self.assertTrue(result["isError"])
        self.assertIn("agent-foundry-install", result["content"][0]["text"])


class CapabilityTests(unittest.TestCase):
    def test_initialize_advertises_only_implemented_capabilities(self):
        server = _server(self)
        response = server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        result = response["result"]
        self.assertEqual(set(result["capabilities"]), {"tools", "resources"})
        self.assertFalse(result["capabilities"]["tools"]["listChanged"])
        self.assertFalse(result["capabilities"]["resources"]["subscribe"])
        # Every advertised capability must answer.
        self.assertIn(
            "tools", server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]
        )
        self.assertIn(
            "resources",
            server.handle({"jsonrpc": "2.0", "id": 3, "method": "resources/list"})["result"],
        )


if __name__ == "__main__":
    unittest.main()
