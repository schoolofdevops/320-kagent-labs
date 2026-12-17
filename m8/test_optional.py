import os
import subprocess
import unittest
from pathlib import Path


class OptionalCheckTest(unittest.TestCase):
    def test_weak_patch_is_rejected_without_learner_work(self):
        script = Path(__file__).with_name("check_optional.py")
        self.assertTrue(script.is_file(), "optional regression checker missing")
        result = subprocess.run(["python3", str(script)], text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                env={"HOME": os.environ["HOME"], "PATH": os.environ["PATH"],
                                     "TERM": "dumb", "LANG": "C.UTF-8"}, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("visible: pass; held-out empty case: rejected", result.stdout)


if __name__ == "__main__":
    unittest.main()
