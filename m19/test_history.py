import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / "platform" / "m19" / "history.py"


def load_history():
    spec = importlib.util.spec_from_file_location("m19_history", SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class HistoryTests(unittest.TestCase):
    def test_source_exists(self):
        self.assertTrue(SOURCE.is_file())

    def test_real_history_and_isolation(self):
        history = load_history()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            outer = root / "outer"
            outer.mkdir()
            subprocess.run(["git", "init", "-q", str(outer)], check=True)
            repo = outer / "fixture"
            with patch.dict(os.environ, {"GIT_DIR": str(outer / ".git"),
                                        "GIT_WORK_TREE": str(outer),
                                        "GIT_CONFIG_COUNT": "1",
                                        "GIT_CONFIG_KEY_0": "core.hooksPath",
                                        "GIT_CONFIG_VALUE_0": "/nonexistent"}, clear=False):
                steps = list(history.revisions(repo))
            self.assertEqual([x[0] for x in steps], ["baseline", "regression", "rollback"])
            self.assertEqual([x[2] for x in steps], [True, False, True])
            for _, commit, enabled in steps:
                self.assertRegex(commit, r"^[0-9a-f]{40}$")
                self.assertIs(history.read(repo, commit), enabled)
            self.assertEqual(subprocess.check_output(
                ["git", "-C", str(repo), "ls-tree", "-r", "--name-only", "HEAD"],
                text=True).splitlines(), ["agent.json"])
            self.assertEqual(subprocess.check_output(
                ["git", "-C", str(repo), "log", "-1", "--format=%s"],
                text=True).strip(), 'Revert "Disable lookup_release tool"')
            self.assertEqual(subprocess.run(
                ["git", "-C", str(outer), "rev-parse", "--verify", "HEAD"],
                capture_output=True).returncode, 128)
            (repo / "agent.json").write_text('{"lookup_release": false}')
            self.assertTrue(history.read(repo, steps[-1][1]))
            with self.assertRaises(FileExistsError):
                list(history.revisions(repo))
            second = list(history.revisions(root / "second"))
            self.assertEqual([x[1] for x in steps], [x[1] for x in second])

    def test_read_rejects_invalid_schema(self):
        history = load_history()
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            steps = list(history.revisions(repo))
            for value in ({"lookup_release": 1}, {}, {"lookup_release": True, "extra": 1}):
                (repo / "agent.json").write_text(json.dumps(value))
                subprocess.run(["git", "-C", str(repo), "add", "agent.json"], check=True)
                subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test",
                                "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false",
                                "commit", "-qm", "invalid"], check=True)
                with self.assertRaises(ValueError):
                    history.read(repo, "HEAD")
            self.assertTrue(history.read(repo, steps[0][1]))


if __name__ == "__main__":
    unittest.main()
