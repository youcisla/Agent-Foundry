import unittest

from agent_foundry.mcp_server import TOOLS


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
            self.assertIs(tool["inputSchema"].get("additionalProperties"), False,
                          tool["name"])

    def test_execute_exposes_new_fields(self):
        execute = next(tool for tool in TOOLS if tool["name"] == "execute")
        props = execute["inputSchema"]["properties"]
        for key in ("seed", "temperature", "verifier", "output_schema"):
            self.assertIn(key, props)
        self.assertIn("kind", props["verifier"]["properties"])
        self.assertIn("spec", props["verifier"]["properties"])
