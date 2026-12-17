import importlib.util
import unittest
import subprocess
import json
import os
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "platform" / "m8" / "extract_patch.py"


class PatchTest(unittest.TestCase):
    def test_accepts_only_one_reviewer_diff(self):
        self.assertTrue(SCRIPT.exists(), "patch validator is missing")
        spec = importlib.util.spec_from_file_location("patch", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        good = ("--- a/reviewer.py\n+++ b/reviewer.py\n@@ -1,3 +1,3 @@\n"
                " def decision(checks):\n"
                '     """Return the release decision for a list of check results."""\n'
                '-    return "release"\n'
                '+    return "release" if checks and all(x == "pass" for x in checks) else "hold"\n')
        self.assertEqual(module.validate(good), good)
        with self.assertRaises(ValueError):
            module.validate(good + "--- a/other.py\n+++ b/other.py\n@@ -1 +1 @@\n-x\n+y\n")
        with self.assertRaises(ValueError):
            module.validate(good.replace("b/reviewer.py", "b/other.py"))
        with self.assertRaises(ValueError):
            module.validate(good.replace('else "hold"', 'else "release"'))

    def test_rejects_wrong_cli_version(self):
        spec = importlib.util.spec_from_file_location("patch", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        stream = [
            {"type": "system", "subtype": "init", "tools": [], "claude_code_version": "0.0"},
            {"type": "result", "is_error": False, "result": module.EXPECTED_PATCH},
        ]
        result = subprocess.run(["python3", str(SCRIPT)],
            input="\n".join(map(json.dumps, stream)) + "\n", text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env={"HOME": os.environ["HOME"], "PATH": os.environ["PATH"]})
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
