import unittest

from agent_foundry.policy import (
    PolicyAction,
    evaluate,
    split_shell_segments,
    suggest_prefix_rule,
)


class PolicySegmentTests(unittest.TestCase):
    def test_split_pipeline(self):
        segments, reason = split_shell_segments("git pull | tee out.txt")
        self.assertEqual(reason, "")
        self.assertEqual(segments, ["git pull", "tee out.txt"])

    def test_quote_aware_split(self):
        segments, _ = split_shell_segments('git commit -m "a; b" && echo ok')
        self.assertEqual(segments, ["git commit -m a; b", "echo ok"])

    def test_unsafe_syntax_has_no_segments(self):
        for command in (
            "echo x > out.txt",
            "cat < in.txt",
            "X=1 python app.py",
            "rm -rf *.tmp",
            "cat <<EOF",
            "echo $(whoami)",
        ):
            segments, reason = split_shell_segments(command)
            self.assertIsNone(segments, command)
            self.assertTrue(reason)

    def test_destructive_segment_confirms(self):
        decision = evaluate(PolicyAction("shell", "echo hi && rm -rf /tmp/x"))
        self.assertEqual(decision.decision, "confirm")
        self.assertEqual(decision.scope, "segment")
        self.assertIn("rm -rf /tmp/x", decision.segments)

    def test_clean_pipeline_allows(self):
        decision = evaluate(PolicyAction("shell", "git pull | tee out.txt"))
        self.assertEqual(decision.decision, "allow")
        self.assertIsNone(decision.prefix_rule)

    def test_prefix_for_single_safe_command(self):
        decision = evaluate(PolicyAction("shell", "git pull"))
        self.assertEqual(decision.decision, "allow")
        self.assertEqual(decision.prefix_rule, ("git", "pull"))

    def test_broad_prefix_rejected(self):
        self.assertIsNone(suggest_prefix_rule("bash -c 'echo hi'"))
        self.assertIsNone(suggest_prefix_rule("python script.py"))

    def test_segment_receipt_differs(self):
        first = evaluate(PolicyAction("shell", "echo a && rm -rf x"))
        second = evaluate(PolicyAction("shell", "echo b && rm -rf y"))
        self.assertNotEqual(first.receipt_hash, second.receipt_hash)
