import importlib.util
import pathlib
import unittest
from unittest.mock import patch

path = pathlib.Path(__file__).resolve().parents[1] / "platform/m12/preflight.py"
spec = importlib.util.spec_from_file_location("m12_preflight", path)
try:
    preflight = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(preflight)
except FileNotFoundError:
    preflight = None


class PreflightTests(unittest.TestCase):
    def test_missing_jq_stops_before_running_any_command(self):
        def which(tool):
            return None if tool == "jq" else f"/work/{tool}"
        with patch.object(preflight.sys, "argv", ["preflight.py", "/work", "demo", "/work/config"]), \
             patch.object(preflight.Path, "is_file", return_value=True), \
             patch.object(preflight.shutil, "which", side_effect=which), \
             patch.object(preflight.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "jq"):
                preflight.main()
            run.assert_not_called()

    def test_scrub_retains_both_docker_selectors(self):
        self.assertIsNotNone(preflight, "M12 preflight not implemented")
        result = preflight.safe_environment({"HOME": "/home/test", "PATH": "/bin",
                                             "DOCKER_HOST": "unix:///a",
                                             "DOCKER_CONTEXT": "chosen", "SECRET": "hidden"})
        self.assertEqual(result["DOCKER_HOST"], "unix:///a")
        self.assertEqual(result["DOCKER_CONTEXT"], "chosen")
        self.assertNotIn("SECRET", result)


if __name__ == "__main__":
    unittest.main()
