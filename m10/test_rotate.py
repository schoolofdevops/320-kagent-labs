import pathlib
import subprocess
import sys
import unittest

FILE = pathlib.Path(__file__).resolve().parents[1] / "platform/m10/rotate.py"


class RotateTest(unittest.TestCase):
    def test_fixture_rotation_only_reports_booleans(self):
        self.assertTrue(FILE.exists(), "rotation fixture missing")
        result = subprocess.run([sys.executable, str(FILE)], capture_output=True, text=True, check=True)
        self.assertIn("original credential accepted before rotation: true", result.stdout)
        self.assertIn("retired credential accepted: false", result.stdout)
        self.assertIn("new credential accepted: true", result.stdout)
        self.assertNotIn("m10-synthetic", result.stdout)


if __name__ == "__main__":
    unittest.main()
