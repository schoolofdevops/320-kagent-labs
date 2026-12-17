import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "platform/m20/ci.py"
sys.path.insert(0, str(ROOT / "platform/m17"))
import matrix


def access_fixture(path):
    path.mkdir()
    cases, logs = [], {"checkout": [], "payments": []}
    for index, (caller, team, destination, target, decision, status) in enumerate(matrix.expected_cases()):
        rid = f"{index + 1:032x}"
        receipt = None if status is None else {
            "request_id": rid, "tool": team + "-tool", "target": target,
            "status": status, "release": matrix.RELEASES[target] if status == 200 else None,
        }
        actor = None if decision == "deny" else {
            "request_id": rid, "actor": team + "-actor", "destination": destination,
            "target": target, "egress": "allow" if status is not None else "deny",
            "tool_result": receipt,
        }
        cases.append(dict(request_id=rid, caller=caller, team=team, destination=destination,
                          target=target, gateway=decision, actor_result=actor))
        if receipt:
            logs[team].append(receipt)
    namespace = "m17-1234567890abcdef"
    (path / "matrix.json").write_text(json.dumps(dict(version=1, namespace=namespace,
        releases=matrix.RELEASES, cases=cases, tool_logs=logs)))
    (path / "journal.json").write_text(json.dumps(dict(namespace=namespace)))
    return cases[5]["request_id"]


class CITest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.core = Path(self.temp.name) / "core"
        self.core.mkdir()

    def cli(self, action):
        return subprocess.run([sys.executable, "-B", str(SCRIPT), action, str(self.core)],
                              text=True, capture_output=True)

    def test_onboard_exercise_and_committed_oracle(self):
        result = self.cli("onboard")
        self.assertEqual(result.returncode, 0, result.stderr)
        checkout = {"repo": "checkout", "tool": "checkout-tool", "release": "checkout-42"}
        payments = {"repo": "payments", "tool": "payments-tool", "release": "payments-17"}
        self.assertEqual(json.loads((ROOT / "m20/checkpoint.json").read_text()),
                         {"version": 1, "teams": {"checkout": checkout}})
        self.assertEqual(json.loads((self.core / "teams.json").read_text()),
                         {"version": 1, "teams": {"checkout": checkout, "payments": payments}})
        rid = access_fixture(self.core / "access")
        result = self.cli("exercise")
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = json.loads((self.core / "ci.json").read_text())
        reviews = json.loads((self.core / "reviews.json").read_text())
        self.assertEqual([r["stage"] for r in rows], ["baseline", "failure"])
        self.assertEqual([r["decision"] for r in reviews], ["approve", "block"])
        self.assertEqual(len(result.stdout.splitlines()), 2)
        result = self.cli("recover")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1)
        rows = json.loads((self.core / "ci.json").read_text())
        reviews = json.loads((self.core / "reviews.json").read_text())
        self.assertEqual([r["stage"] for r in rows], ["baseline", "failure", "recovery"])
        self.assertEqual([r["actual"] for r in rows], [17, 18, 17])
        self.assertEqual([r["expected"] for r in rows], [17, 17, 17])
        self.assertEqual([r["passed"] for r in rows], [True, False, True])
        self.assertEqual([r["commit"] for r in rows], [
            "57c5731364d805a2379fb31356d3f987222cedab",
            "444809bf46ea327caf780e51943f7d9f6b8bd740",
            "eab0fcfe00e6986f0a38785d7da36ca3236588cd"])
        self.assertEqual([r["decision"] for r in reviews], ["approve", "block", "approve"])
        self.assertEqual([r["request_id"] for r in reviews], [rid] * 3)
        self.assertEqual([r["commit"] for r in rows], [r["commit"] for r in reviews])
        self.assertTrue(all(r["release"] == "payments-17" and len(r["commit"]) == 40 for r in rows))
        spec = importlib.util.spec_from_file_location("ci", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual([module.read_value(self.core / "payments", r["commit"]) for r in rows], [17, 18, 17])
        repo = self.core / "payments"
        reverted_tree = subprocess.check_output(["git", "-C", str(repo), "rev-parse",
                                                rows[2]["commit"] + "^{tree}"], text=True).strip()
        original_tree = subprocess.check_output(["git", "-C", str(repo), "rev-parse",
                                                rows[0]["commit"] + "^{tree}"], text=True).strip()
        self.assertEqual(reverted_tree, original_tree)
        self.assertNotEqual(self.cli("exercise").returncode, 0)
        self.assertNotEqual(self.cli("recover").returncode, 0)

    def test_refuses_reuse_and_unverified_access(self):
        (self.core / "unrelated").write_text("keep")
        self.assertNotEqual(self.cli("onboard").returncode, 0)
        self.assertEqual((self.core / "unrelated").read_text(), "keep")
        (self.core / "unrelated").unlink()
        self.assertEqual(self.cli("onboard").returncode, 0)
        access_fixture(self.core / "access")
        path = self.core / "access/matrix.json"
        evidence = json.loads(path.read_text())
        evidence["tool_logs"]["payments"][0]["status"] = 403
        path.write_text(json.dumps(evidence))
        self.assertNotEqual(self.cli("exercise").returncode, 0)
        self.assertFalse((self.core / "ci.json").exists())
        self.assertEqual(json.loads(path.read_text()), evidence)

    def test_rejects_symlinked_payments_repo_without_touching_target(self):
        self.assertEqual(self.cli("onboard").returncode, 0)
        access_fixture(self.core / "access")
        repo = self.core / "payments"
        target = Path(self.temp.name) / "outside"
        repo.rename(target)
        repo.symlink_to(target, target_is_directory=True)
        before = (target / "app.json").read_bytes()
        self.assertNotEqual(self.cli("exercise").returncode, 0)
        self.assertEqual((target / "app.json").read_bytes(), before)

    def test_rejects_reverted_history_without_evidence(self):
        self.assertEqual(self.cli("onboard").returncode, 0)
        access_fixture(self.core / "access")
        self.assertEqual(self.cli("exercise").returncode, 0)
        self.assertEqual(self.cli("recover").returncode, 0)
        (self.core / "ci.json").unlink()
        (self.core / "reviews.json").unlink()
        self.assertNotEqual(self.cli("exercise").returncode, 0)

    def test_recovery_rejects_tampered_records_and_dirty_repository(self):
        self.assertEqual(self.cli("onboard").returncode, 0)
        access_fixture(self.core / "access")
        self.assertEqual(self.cli("exercise").returncode, 0)
        path = self.core / "reviews.json"
        original = path.read_text()
        records = json.loads(original)
        records[1]["decision"] = "approve"
        path.write_text(json.dumps(records))
        self.assertNotEqual(self.cli("recover").returncode, 0)
        path.write_text(original)
        app = self.core / "payments/app.json"
        original_app = app.read_text()
        app.write_text("unrelated\n")
        self.assertNotEqual(self.cli("recover").returncode, 0)
        app.write_text(original_app)
        self.assertEqual(self.cli("recover").returncode, 0)

    def test_recovery_rejects_hardlinked_evidence_without_overwriting(self):
        self.assertEqual(self.cli("onboard").returncode, 0)
        access_fixture(self.core / "access")
        self.assertEqual(self.cli("exercise").returncode, 0)
        external = Path(self.temp.name) / "external.json"
        path = self.core / "reviews.json"
        os.link(path, external)
        original = external.read_bytes()
        self.assertNotEqual(self.cli("recover").returncode, 0)
        self.assertEqual(external.read_bytes(), original)

    def test_exercise_rejects_hardlinked_app_without_overwriting(self):
        self.assertEqual(self.cli("onboard").returncode, 0)
        access_fixture(self.core / "access")
        app = self.core / "payments/app.json"
        external = Path(self.temp.name) / "external-app.json"
        os.link(app, external)
        original = external.read_bytes()
        self.assertNotEqual(self.cli("exercise").returncode, 0)
        self.assertEqual(external.read_bytes(), original)

    def test_rejects_boolean_inventory_version(self):
        self.assertEqual(self.cli("onboard").returncode, 0)
        access_fixture(self.core / "access")
        path = self.core / "teams.json"
        inventory = json.loads(path.read_text())
        inventory["version"] = True
        path.write_text(json.dumps(inventory))
        self.assertNotEqual(self.cli("exercise").returncode, 0)

    def test_rejects_linked_core_git_and_app(self):
        for part in ("core", "git", "app"):
            with self.subTest(part=part), tempfile.TemporaryDirectory() as temporary:
                old_core = self.core
                self.core = Path(temporary) / "core"
                self.core.mkdir()
                self.assertEqual(self.cli("onboard").returncode, 0)
                access_fixture(self.core / "access")
                path = {"core": self.core, "git": self.core / "payments/.git",
                        "app": self.core / "payments/app.json"}[part]
                target = path.with_name(path.name + "-original")
                path.rename(target)
                path.symlink_to(target, target_is_directory=part != "app")
                self.assertNotEqual(self.cli("exercise").returncode, 0)
                self.core = old_core

    def test_rejects_missing_owner_marker(self):
        self.assertEqual(self.cli("onboard").returncode, 0)
        access_fixture(self.core / "access")
        marker = self.core / ".m20-owned"
        marker.unlink()
        self.assertNotEqual(self.cli("exercise").returncode, 0)

    def test_rejects_different_single_commit_with_identical_data(self):
        self.assertEqual(self.cli("onboard").returncode, 0)
        access_fixture(self.core / "access")
        spec = importlib.util.spec_from_file_location("ci", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.git(self.core / "payments", "commit", "--amend", "-q", "-m",
                   "Unrelated baseline", date="2000-01-01T00:00:00+0000")
        self.assertNotEqual(self.cli("exercise").returncode, 0)


if __name__ == "__main__":
    unittest.main()
