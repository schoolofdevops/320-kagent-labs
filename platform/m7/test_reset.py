import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("wait-reset.sh")


class ResetTest(unittest.TestCase):
    def test_remaining_m7_actor_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            tool = Path(d) / "kubectl"
            tool.write_text('#!/bin/sh\nprintf "kagent session-x kagent/m7-readiness-abc\\n"\n')
            tool.chmod(0o755)
            p = subprocess.run(["bash", str(SCRIPT), "config", "kind-test", "session-x", "1"],
                               env={"PATH": f"{d}:{os.environ['PATH']}"}, capture_output=True, text=True)
            self.assertNotEqual(p.returncode, 0)

    def test_prior_actors_do_not_block(self):
        with tempfile.TemporaryDirectory() as d:
            tool = Path(d) / "kubectl"
            tool.write_text('#!/bin/sh\nprintf "kagent session-prior kagent/revision-reviewer-abc\\n"\n')
            tool.chmod(0o755)
            p = subprocess.run(["bash", str(SCRIPT), "config", "kind-test", "session-x", "1"],
                               env={"PATH": f"{d}:{os.environ['PATH']}"}, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)

    def test_inventory_failure_is_not_empty(self):
        with tempfile.TemporaryDirectory() as d:
            tool = Path(d) / "kubectl"
            tool.write_text('#!/bin/sh\nexit 1\n')
            tool.chmod(0o755)
            p = subprocess.run(["bash", str(SCRIPT), "config", "kind-test", "session-x", "1"],
                               env={"PATH": f"{d}:{os.environ['PATH']}"}, capture_output=True, text=True)
            self.assertNotEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
