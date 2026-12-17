import unittest
import os
import subprocess
import tempfile
import json
from pathlib import Path


class HelpersTest(unittest.TestCase):
    def test_required_helpers_exist(self):
        root = Path(__file__).resolve().parents[1] / "platform" / "m8"
        missing = [name for name in ("setup.sh", "run.sh", "container.sh", "reset.sh")
                   if not (root / name).is_file()]
        self.assertEqual(missing, [], f"missing helper scripts: {missing}")

    def test_cli_mounts_no_writable_host_directory(self):
        root = Path(__file__).resolve().parents[1] / "platform" / "m8"
        run = (root / "run.sh").read_text()
        setup = (root / "setup.sh").read_text()
        self.assertNotIn('dst=/work"', run)
        self.assertNotIn("chmod 777", setup)
        self.assertNotIn("chmod -R a+rwX", setup)
        self.assertIn("dst=/fixture/claude,readonly", run)

    def test_denial_requires_a_real_non_noop_commit(self):
        root = Path(__file__).resolve().parents[1] / "platform" / "m8"
        result = subprocess.run(["sh", "run.sh", "deny"], cwd=root, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                env={"HOME": os.environ["HOME"], "PATH": os.environ["PATH"],
                                     "TERM": "dumb", "LANG": "C.UTF-8"}, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("non-noop commit verified", result.stdout)
        self.assertIn("remote owner: 0", result.stdout)
        self.assertIn("remote ref unchanged:", result.stdout)
        self.assertNotIn("dubious ownership", result.stdout)

    def test_managed_evidence_projection(self):
        root = Path(__file__).resolve().parents[1] / "platform" / "m8"
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p / "invoke.json").write_text(json.dumps({"task": {"status": {"state": "TASK_STATE_COMPLETED"}}}))
            (p / "session-deleted.json").write_text(json.dumps({"session": {"state": "RUNTIME_STATE_DELETED"}}))
            (p / "fixture.log").write_text("POST /v1/messages stream=True input_marker=True\n")
            (p / "cleanup.txt").write_text("Owned objects and session deletion verified.\n")
            result = subprocess.run(["sh", "run.sh", "inspect", d], cwd=root,
                text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                env={"HOME": os.environ["HOME"], "PATH": os.environ["PATH"]})
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertIn("task: TASK_STATE_COMPLETED", result.stdout)
            self.assertIn("session: RUNTIME_STATE_DELETED", result.stdout)


if __name__ == "__main__":
    unittest.main()
