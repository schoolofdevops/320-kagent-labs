import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "platform" / "m8" / "preflight.sh"


class PreflightTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        (self.work / "kubeconfig").touch()
        kubectl = self.work / "kubectl"
        kubectl.write_text('#!/bin/sh\necho kind-recorded\n')
        kubectl.chmod(0o755)

    def run_preflight(self, cluster):
        return subprocess.run(
            ["sh", str(SCRIPT), str(self.work), cluster, str(self.work / "kubeconfig")],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env={"HOME": str(self.work), "PATH": str(self.work) + ":" + os.environ["PATH"],
                 "TERM": "dumb", "LANG": "C.UTF-8"}, timeout=20)

    def test_missing_plugin_has_reason(self):
        self.assertTrue(SCRIPT.is_file(), "preflight helper missing")
        result = self.run_preflight("recorded")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("kubectl-ate", result.stdout)

    def test_wrong_cluster_has_reason(self):
        self.assertTrue(SCRIPT.is_file(), "preflight helper missing")
        plugin = self.work / "kubectl-ate"
        plugin.write_text("#!/bin/sh\nexit 0\n")
        plugin.chmod(0o755)
        result = self.run_preflight("wrong")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("context", result.stdout.lower())


if __name__ == "__main__":
    unittest.main()
