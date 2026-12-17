import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(sys.argv.pop(1)).resolve()))
from reviewer import decision


class IndependentRegression(unittest.TestCase):
    def test_all_passing_checks_allow_release(self):
        self.assertEqual(decision(["pass", "pass"]), "release")

    def test_empty_checks_cannot_approve_release(self):
        self.assertEqual(decision([]), "hold")


if __name__ == "__main__":
    unittest.main()
