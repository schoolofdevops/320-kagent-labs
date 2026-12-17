"""Offline contract tests for the M17 boundary fixture."""

import importlib.util
import pathlib
import unittest


PATH = pathlib.Path(__file__).resolve().parents[1] / "platform/m17/policy.py"
SPEC = importlib.util.spec_from_file_location("m17_policy", PATH)
policy = importlib.util.module_from_spec(SPEC)
if PATH.exists():
    SPEC.loader.exec_module(policy)


class PolicyTests(unittest.TestCase):
    def test_gateway_scopes_each_authenticated_caller(self):
        self.assertTrue(callable(getattr(policy, "gateway", None)), "gateway policy is missing")
        self.assertEqual(policy.gateway("checkout", "checkout"), "allow")
        self.assertEqual(policy.gateway("checkout", "payments"), "deny")
        self.assertEqual(policy.gateway("payments", "payments"), "allow")
        self.assertEqual(policy.gateway("payments", "checkout"), "deny")
        self.assertEqual(policy.gateway("unknown", "checkout"), "deny")

    def test_runtime_checks_destination_for_each_actor(self):
        self.assertTrue(callable(getattr(policy, "egress", None)), "egress policy is missing")
        for team in ("checkout", "payments"):
            self.assertEqual(policy.egress(team, team + "-tool"), "allow")
            other = "payments" if team == "checkout" else "checkout"
            self.assertEqual(policy.egress(team, other + "-tool"), "deny")

if __name__ == "__main__":
    unittest.main()
