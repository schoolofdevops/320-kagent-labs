import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "platform/m17"))
import matrix


class VerifyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.core = self.base / "core"
        self.core.mkdir()
        self.platform = self.base / "platform"
        shutil.copytree(ROOT / "platform/m17", self.platform / "m17")
        (self.platform / "m20").mkdir()
        shutil.copy(ROOT / "platform/m20/verify.py", self.platform / "m20/verify.py") if (ROOT / "platform/m20/verify.py").exists() else None
        (self.platform / "m20/ci.py").write_text(
            "import os, subprocess\n"
            "def read_value(repo, commit):\n"
            "    return int(subprocess.check_output(['git', '-C', str(repo), 'show', commit + ':value'], text=True, env={'PATH': os.defpath}))\n"
        )
        self.write("teams.json", {"version": 1, "teams": {
            "checkout": {"repo": "checkout", "tool": "checkout-tool", "release": "checkout-42"},
            "payments": {"repo": "payments", "tool": "payments-tool", "release": "payments-17"}}})
        for team in ("checkout", "payments"):
            repo = self.core / team
            repo.mkdir()
            self.git(repo, "init", "-q")
            self.git(repo, "config", "user.name", "Test")
            self.git(repo, "config", "user.email", "test@example.invalid")
            for value in ([42] if team == "checkout" else [17, 18, 17]):
                (repo / "value").write_text(str(value))
                self.git(repo, "add", "value")
                self.git(repo, "commit", "-qm", str(value))
            if team == "payments":
                commits = self.git(repo, "rev-list", "--reverse", "HEAD").splitlines()
        stages = ("baseline", "failure", "recovery")
        self.write("ci.json", [dict(stage=s, commit=c, release="payments-17",
            expected=17, actual=a, passed=p) for s, c, a, p in
            zip(stages, commits, (17, 18, 17), (True, False, True))])
        access = self.core / "access"
        access.mkdir()
        cases, logs = [], {"checkout": [], "payments": []}
        for index, (caller, team, dest, target, decision, status) in enumerate(matrix.expected_cases()):
            rid = f"{index + 1:032x}"
            receipt = None if status is None else dict(request_id=rid, tool=team + "-tool",
                target=target, status=status, release=matrix.RELEASES[target] if status == 200 else None)
            actor = None if decision == "deny" else dict(request_id=rid, actor=team + "-actor",
                destination=dest, target=target, egress="allow" if status is not None else "deny",
                tool_result=receipt)
            cases.append(dict(request_id=rid, caller=caller, team=team, destination=dest,
                target=target, gateway=decision, actor_result=actor))
            if receipt:
                logs[team].append(receipt)
        namespace = "m17-1234567890abcdef"
        (access / "matrix.json").write_text(json.dumps(dict(version=1, namespace=namespace,
            releases=matrix.RELEASES, cases=cases, tool_logs=logs)))
        (access / "journal.json").write_text(json.dumps(dict(namespace=namespace)))
        self.write("reviews.json", [dict(stage=s, commit=c, release="payments-17",
            decision=d, request_id=cases[5]["request_id"]) for s, c, d in
            zip(stages, commits, ("approve", "block", "approve"))])

    def git(self, repo, *args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    def write(self, filename, value):
        (self.core / filename).write_text(json.dumps(value))

    def run_verifier(self, env=None):
        return subprocess.run([sys.executable, "-B", str(self.platform / "m20/verify.py"),
                               str(self.core)], text=True, capture_output=True, env=env)

    def test_valid_evidence(self):
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("production", result.stdout.lower())

    def test_changed_evidence_is_rejected(self):
        for filename, change in (
            ("ci.json", lambda rows: rows[1].update(actual=17, passed=True)),
            ("ci.json", lambda rows: rows.append(rows[0])),
            ("reviews.json", lambda rows: rows[1].update(request_id="f" * 32)),
            ("teams.json", lambda data: data["teams"]["payments"].update(repo="checkout")),
            ("access/matrix.json", lambda data: data["tool_logs"]["payments"].pop()),
        ):
            with self.subTest(filename=filename):
                path = self.core / filename
                original = path.read_text()
                data = json.loads(original)
                change(data)
                path.write_text(json.dumps(data))
                self.assertNotEqual(self.run_verifier().returncode, 0)
                path.write_text(original)

    def test_symlink_repository_is_rejected(self):
        repo = self.core / "checkout"
        moved = self.base / "moved"
        repo.rename(moved)
        repo.symlink_to(moved, target_is_directory=True)
        self.assertNotEqual(self.run_verifier().returncode, 0)

    def test_checkout_committed_value_is_checked(self):
        repo = self.core / "checkout"
        (repo / "value").write_text("43")
        self.git(repo, "add", "value")
        self.git(repo, "commit", "-qm", "wrong release")
        self.assertNotEqual(self.run_verifier().returncode, 0)

    def test_dirty_worktrees_are_rejected(self):
        for team in ("checkout", "payments"):
            with self.subTest(team=team):
                path = self.core / team / "value"
                original = path.read_text()
                path.write_text("999")
                self.assertNotEqual(self.run_verifier().returncode, 0)
                path.write_text(original)

    def test_git_environment_overrides_are_ignored(self):
        env = dict(os.environ, GIT_DIR=str(self.core / "checkout/.git"),
                   GIT_WORK_TREE=str(self.core / "checkout"))
        result = self.run_verifier(env)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
