"""T10: structured constraints compose by conjunction and use a real validator."""

import unittest
from unittest.mock import patch

from agent_foundry.executor import execute, schema_errors
from agent_foundry.models import ExecuteRequest

SCHEMA = {
    "type": "object",
    "properties": {"status": {"enum": ["ok"]}},
    "required": ["status"],
    "additionalProperties": False,
}


def _run(text, **kwargs):
    with patch("agent_foundry.executor.complete", return_value=(text, 5, 0.0)):
        return execute(
            ExecuteRequest(skill_id="generic-reasoning", prompt="p", **kwargs),
            model="test-model",
            skill_paths={},
        )


class StructuredConstraintTests(unittest.TestCase):
    def test_verifier_failure_wins_over_schema_pass(self):
        resp = _run(
            '{"status": "ok"}',
            output_schema=SCHEMA,
            verifier={"kind": "missing-verifier", "spec": {}},
        )
        self.assertFalse(resp.success)
        self.assertEqual(resp.schema_status, "pass")
        self.assertEqual(resp.verifier_status, "unknown")
        self.assertEqual(resp.failure_kind, "schema")

    def test_verifier_pass_does_not_clear_schema_failure(self):
        resp = _run(
            '{"status": "bad"}',
            output_schema=SCHEMA,
            verifier={"kind": "json_schema", "spec": {"schema": {}}},
        )
        self.assertFalse(resp.success)
        self.assertEqual(resp.schema_status, "fail")
        self.assertEqual(resp.verifier_verdict, "pass")

    def test_schema_and_verifier_pass(self):
        resp = _run(
            '{"status": "ok"}',
            output_schema=SCHEMA,
            verifier={"kind": "json_schema", "spec": {"schema": SCHEMA}},
        )
        self.assertTrue(resp.success)
        self.assertEqual(resp.schema_status, "pass")
        self.assertEqual(resp.verifier_status, "pass")

    def test_enum_and_additional_properties_enforced(self):
        self.assertTrue(schema_errors({"status": "nope"}, SCHEMA))
        self.assertTrue(schema_errors({"status": "ok", "extra": 1}, SCHEMA))
        self.assertEqual(schema_errors({"status": "ok"}, SCHEMA), [])

    def test_range_and_length_keywords(self):
        schema = {"type": "integer", "minimum": 3, "maximum": 5}
        self.assertTrue(schema_errors(2, schema))
        self.assertEqual(schema_errors(4, schema), [])
        schema = {"type": "string", "maxLength": 2}
        self.assertTrue(schema_errors("abc", schema))

    def test_external_ref_rejected(self):
        errors = schema_errors({}, {"$ref": "https://example.com/schema.json"})
        self.assertTrue(errors)
        self.assertIn("external $ref", errors[0])

    def test_unsupported_dialect_rejected(self):
        errors = schema_errors({}, {"$schema": "http://x/draft-04/schema#"})
        self.assertTrue(errors)
        self.assertIn("unsupported schema dialect", errors[0])

    def test_one_bounded_repair_still_applies(self):
        with patch(
            "agent_foundry.executor.complete",
            side_effect=[("not json", 5, 0.0), ('{"status": "ok"}', 5, 0.0)],
        ):
            resp = execute(
                ExecuteRequest(skill_id="generic-reasoning", prompt="p", output_schema=SCHEMA),
                model="test-model",
                skill_paths={},
            )
        self.assertTrue(resp.success)
        self.assertEqual(resp.repairs, 1)


if __name__ == "__main__":
    unittest.main()
