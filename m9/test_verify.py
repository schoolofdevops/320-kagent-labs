import importlib.util
import pathlib
import unittest

path = pathlib.Path(__file__).resolve().parents[1] / "platform/m9/verify.py"
spec = importlib.util.spec_from_file_location("verify", path)
try:
    verify = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verify)
except FileNotFoundError:
    verify = None


class VerificationTests(unittest.TestCase):
    def test_rejects_denied_misreported_as_empty(self):
        self.assertIsNotNone(verify, "independent verifier is missing")
        self.assertFalse(verify.matches('tools/call: status=empty release=beta',
                                        "denied", True))
        self.assertTrue(verify.matches('tools/call: status=denied release=beta',
                                       "denied", True))


if __name__ == "__main__":
    unittest.main()
