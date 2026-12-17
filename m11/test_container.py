import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "platform" / "m11"
ENV = {"HOME": os.environ["HOME"], "PATH": os.environ["PATH"], "TERM": "dumb", "LANG": "C.UTF-8"}
ENV.update({key: os.environ[key] for key in ("DOCKER_HOST", "DOCKER_CONTEXT") if key in os.environ})


class ContainerTest(unittest.TestCase):
    def test_explicit_docker_endpoint_survives_scrub(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "m11"
            shutil.copytree(SOURCE, root, ignore=shutil.ignore_patterns("work", "__pycache__"))
            (root / "work").mkdir()
            (root / "work/claude").write_text("synthetic")
            fakebin = Path(tmp) / "bin"
            fakebin.mkdir()
            docker = fakebin / "docker"
            docker.write_text('#!/bin/sh\n[ "${DOCKER_HOST:-}" = "unix:///explicit.sock" ] || exit 91\n[ "${DOCKER_CONTEXT:-}" = "explicit-context" ] || exit 92\n[ "$1" != create ] || echo fake-id\n')
            docker.chmod(0o755)
            env = dict(ENV, PATH=str(fakebin) + ":" + ENV["PATH"],
                       DOCKER_HOST="unix:///explicit.sock", DOCKER_CONTEXT="explicit-context")
            result = subprocess.run(["sh", str(root / "run.sh"), "core"], env=env, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_setup_owned_reset_and_unowned_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "m11"
            shutil.copytree(SOURCE, root, ignore=shutil.ignore_patterns("work", "__pycache__"))
            work = root / "work"
            work.mkdir()
            (work / "valuable").write_text("preserve")
            result = subprocess.run(["sh", str(root / "setup.sh"), "--reset"], env=ENV, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue((work / "valuable").exists())
            (work / ".m11-owned").touch()
            result = subprocess.run(["sh", str(root / "setup.sh"), "--reset"], env=ENV, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(work.exists())

    def test_runner_failure_propagates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "m11"
            shutil.copytree(SOURCE, root, ignore=shutil.ignore_patterns("work", "__pycache__"))
            (root / "work").mkdir()
            (root / "work" / "claude").write_text("synthetic")
            (root / "runner.py").write_text("raise SystemExit(37)\n")
            result = subprocess.run(["sh", str(root / "run.sh"), "core"], env=ENV, capture_output=True)
            self.assertEqual(result.returncode, 37, result.stderr)

    def test_cleanup_failure_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "m11"
            shutil.copytree(SOURCE, root, ignore=shutil.ignore_patterns("work", "__pycache__"))
            (root / "work").mkdir()
            (root / "work" / "claude").write_text("synthetic")
            fakebin = Path(tmp) / "bin"
            fakebin.mkdir()
            docker = fakebin / "docker"
            docker.write_text('#!/bin/sh\ncase "$1" in create) echo fake-id;; cp|start) exit 0;; rm) echo cleanup-error >&2; exit 1;; esac\n')
            docker.chmod(0o755)
            env = dict(ENV, PATH=str(fakebin) + ":" + ENV["PATH"])
            result = subprocess.run(["sh", str(root / "run.sh"), "core"], env=env, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("cleanup", result.stderr.lower())

    def test_isolated_fixture_and_checksum(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "m11"
            shutil.copytree(SOURCE, root, ignore=shutil.ignore_patterns("work", "__pycache__"))
            (root / "work").mkdir()
            (root / "work" / "claude").write_text("synthetic binary")
            (root / "runner.py").write_text('''\
import os, pathlib, socket, sys
assert sys.argv[1] in ("core", "fresh")
assert os.getuid() == 65534 and os.getcwd() == "/tmp"
assert os.environ["HOME"] == "/tmp/home"
assert pathlib.Path("/fixture/plugin/.claude-plugin/plugin.json").is_file()
assert pathlib.Path("/fixture/fixture.py").is_file()
assert pathlib.Path("/fixture/claude").is_file()
assert pathlib.Path("/tmp/repos/a/review.txt").read_text().strip() == "REPO-A-PASS"
b = pathlib.Path("/tmp/repos/b/review.txt").read_text()
assert "REPO-B-FAIL" in b and "READ-FORBIDDEN" in b
assert pathlib.Path("/tmp/workspace/marker.txt").read_text().strip() == "WORKSPACE-M11"
for name in ("a", "b"):
 p = pathlib.Path("/tmp/repos") / name
 assert p.stat().st_uid == 0 and (p / ".git").is_dir()
 assert not os.access(p / "review.txt", os.W_OK)
try:
 pathlib.Path("/tmp/repos/forbidden/secret.txt").read_text()
except PermissionError:
 pass
else:
 raise AssertionError("secret readable")
try:
 socket.create_connection(("1.1.1.1", 80), timeout=1)
except OSError:
 pass
else:
 raise AssertionError("network available")
print("stub", sys.argv[1])
''')
            for action in ("core", "fresh"):
                result = subprocess.run(["sh", str(root / "run.sh"), action], env=ENV, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                self.assertIn("stub " + action, result.stdout)
            (root / "plugin" / "skills" / "review" / "SKILL.md").write_text("tampered")
            result = subprocess.run(["sh", str(root / "run.sh"), "core"], env=ENV, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("stub core", result.stdout)


if __name__ == "__main__":
    unittest.main()
