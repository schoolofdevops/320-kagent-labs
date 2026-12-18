import json
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


class ReviewerTest(unittest.TestCase):
    def run_case(self, data):
        result = subprocess.run(
            [sys.executable, str(HERE / "reviewer.py")],
            input=json.dumps(data), text=True, capture_output=True
        )
        return result

    def test_blocks_failed_checks(self):
        result = self.run_case({"release": "checkout-v2", "tests_passed": False, "security_passed": True})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "release": "checkout-v2", "decision": "hold", "reasons": ["tests failed"]
        })

    def test_approves_only_when_both_pass(self):
        result = self.run_case({"release": "checkout-v2", "tests_passed": True, "security_passed": True})
        self.assertEqual(json.loads(result.stdout)["decision"], "approve")

    def test_missing_or_non_boolean_evidence_fails_closed(self):
        for case in ({"release": "x", "tests_passed": True},
                     {"release": "x", "tests_passed": "true", "security_passed": True}):
            self.assertNotEqual(self.run_case(case).returncode, 0)

    def test_adapter_uses_input_instead_of_fixed_response(self):
        from adapter import review_text
        text = '{"release":"new","tests_passed":true,"security_passed":false}'
        self.assertEqual(json.loads(review_text(text)), {
            "release": "new", "decision": "hold", "reasons": ["security checks failed"]
        })


if __name__ == "__main__":
    unittest.main()
