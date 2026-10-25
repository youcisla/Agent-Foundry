import unittest

from agent_foundry.config import Config
from agent_foundry.mcp_server import TOOLS, McpServer


class McpContractTests(unittest.TestCase):
    def test_names_unique(self):
        names = [tool["name"] for tool in TOOLS]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(len(names), 10)

    def test_descriptions_are_contracts(self):
        for tool in TOOLS:
            description = tool["description"]
            self.assertIn("Use when:", description, tool["name"])
            self.assertIn("Returns:", description, tool["name"])
            self.assertLessEqual(len(description), 500, tool["name"])
        total = sum(len(tool["description"]) for tool in TOOLS)
        self.assertLessEqual(total, 5000)

    def test_schemas_are_closed(self):
        for tool in TOOLS:
            self.assertIs(tool["inputSchema"].get("additionalProperties"), False, tool["name"])

    def test_execute_exposes_new_fields(self):
        execute = next(tool for tool in TOOLS if tool["name"] == "execute")
        props = execute["inputSchema"]["properties"]
        for key in ("seed", "temperature", "verifier", "output_schema"):
            self.assertIn(key, props)
        self.assertIn("kind", props["verifier"]["properties"])
        self.assertIn("spec", props["verifier"]["properties"])


class McpProtocolTests(unittest.TestCase):
    def setUp(self):
        self.server = McpServer(Config())

    def test_non_object_message_is_invalid_request(self):
        response = self.server.handle(["not", "an", "object"])
        self.assertEqual(response["error"]["code"], -32600)

    def test_notifications_get_no_response(self):
        self.assertIsNone(self.server.handle({"jsonrpc": "2.0", "method": "tools/list"}))
        self.assertIsNone(
            self.server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
        )

    def test_unknown_method_is_method_not_found(self):
        response = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "nope"})
        self.assertEqual(response["error"]["code"], -32601)

    def test_unknown_tool_is_invalid_params(self):
        response = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "nope", "arguments": {}},
            }
        )
        self.assertEqual(response["error"]["code"], -32602)

    def test_extra_argument_key_rejected_by_schema(self):
        response = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "plan", "arguments": {"prompt": "x", "surprise": 1}},
            }
        )
        self.assertTrue(response["result"]["isError"])
        self.assertIn("surprise", response["result"]["content"][0]["text"])

    def test_missing_required_argument_rejected(self):
        response = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "plan", "arguments": {"max_results": 3}},
            }
        )
        self.assertTrue(response["result"]["isError"])

    def test_valid_arguments_reach_handler(self):
        response = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "plan", "arguments": {"prompt": "x"}},
            }
        )
        # No index in the default config: validation passed, handler failed.
        self.assertTrue(response["result"]["isError"])
        self.assertIn("index", response["result"]["content"][0]["text"].lower())
