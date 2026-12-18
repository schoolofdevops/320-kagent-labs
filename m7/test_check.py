import json
import subprocess
import tempfile
import unittest
from pathlib import Path

CHECK = Path(__file__).with_name("check.py")


def write_evidence(p):
    response = {"decision": "hold", "reasons": ["tests failed"], "release": "checkout-v2"}
    task = {"id": "task-1", "contextId": "session-1", "status": {"state": "TASK_STATE_COMPLETED"},
            "artifacts": [{"parts": [{"text": json.dumps(response)}]}]}
    files = {"local.json": response, "invoke.json": {"task": task},
             "get.json": {"result": task}, "session.json": {"session": {"id": "session-1"}},
             "deleted.json": {"session": {"id": "session-1", "state": "RUNTIME_STATE_DELETED"}},
             "broken.json": {"kind": "Agent", "metadata": {"name": "m7-readiness", "namespace": "kagent", "uid": "uid-1", "generation": 1}, "status": {"desiredRevision": "123456789abc" + "0" * 52, "conditions": [{"type": "Ready", "status": "False", "observedGeneration": 1}]}},
             "recovered.json": {"kind": "Agent", "metadata": {"name": "m7-readiness", "namespace": "kagent", "uid": "uid-1", "generation": 1}, "status": {"observedGeneration": 1, "desiredRevision": "1" * 64, "latestSuccessfulRevision": "1" * 64, "conditions": [{"type": "Ready", "status": "True", "observedGeneration": 1}]}}}
    for name, data in files.items():
        (p / name).write_text(json.dumps(data))
    probe = {"err": "8081/readyz: connection refused", "template": "m7-readiness-123456789abc",
             "time": "2026-12-17T14:01:00Z", "boundary": "2026-12-17T14:00:00Z"}
    (p / "probe.json").write_text(json.dumps(probe))
    (p / "readiness-boundary.txt").write_text(probe["boundary"] + "\n")
    (p / "notfound.txt").write_text("rpc error: code = NotFound desc = Session not found")
    (p / "cleanup.txt").write_text("M7 cleanup verified\n")
    (p / "substrate-reset.txt").write_text("M7 Actors and ActorTemplates absent\n")
    return files, task, probe


class EvidenceCheck(unittest.TestCase):
    def test_recovery_evidence_cannot_be_stale_or_unrelated(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write_evidence(root)
            broken = json.loads((root / "broken.json").read_text())
            recovered = json.loads((root / "recovered.json").read_text())
            for optimized in (False, True):
                command = ["python3"] + (["-O"] if optimized else []) + [str(CHECK), d]
                good = subprocess.run(command, capture_output=True, text=True)
                self.assertEqual(good.returncode, 0, good.stdout + good.stderr)
                self.assertEqual(good.stdout, "PASS: local, managed, readiness, and cleanup evidence\n")
                cases = {
                    "wrong successful revision": ("status", "latestSuccessfulRevision", broken["status"]["desiredRevision"]),
                    "unchanged revision": ("status", "desiredRevision", broken["status"]["desiredRevision"]),
                    "invalid revision": ("status", "desiredRevision", "z" * 64),
                    "different uid": ("metadata", "uid", "other"),
                    "empty uid": ("metadata", "uid", ""),
                    "wrong name": ("metadata", "name", "other"),
                    "wrong namespace": ("metadata", "namespace", "other"),
                    "wrong kind": (None, "kind", "Other"),
                    "stale Ready": ("ready", "observedGeneration", 0),
                    "stale recovered status": ("status", "observedGeneration", 0),
                    "not Ready": ("ready", "status", "False"),
                }
                for label, (section, key, value) in cases.items():
                    with self.subTest(optimized=optimized, case=label):
                        altered = json.loads(json.dumps(recovered))
                        target = (next(c for c in altered["status"]["conditions"] if c["type"] == "Ready")
                                  if section == "ready" else altered if section is None else altered[section])
                        target[key] = value
                        (root / "recovered.json").write_text(json.dumps(altered))
                        bad = subprocess.run(command, capture_output=True, text=True)
                        self.assertNotEqual(bad.returncode, 0, bad.stdout + bad.stderr)
                        (root / "recovered.json").write_text(json.dumps(recovered))

    def test_incomplete_evidence_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = subprocess.run(["python3", str(CHECK), d], capture_output=True, text=True)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("FAIL", p.stdout)

    def test_matching_evidence_is_accepted_and_changed_task_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            files, task, probe = write_evidence(p)
            good = subprocess.run(["python3", str(CHECK), d], capture_output=True, text=True)
            self.assertEqual(good.returncode, 0, good.stdout + good.stderr)
            (p / "deleted.json").write_text("")
            (p / "delete-error.txt").write_text("rpc error: code = NotFound desc = Session not found")
            (p / "reconciled.json").write_text(json.dumps({"id": "session-1", "reason": "delete-and-read-notfound"}))
            reconciled = subprocess.run(["python3", str(CHECK), d], capture_output=True, text=True)
            self.assertEqual(reconciled.returncode, 0, reconciled.stdout)
            (p / "deleted.json").write_text(json.dumps(files["deleted.json"]))
            task["id"] = "different"
            (p / "get.json").write_text(json.dumps({"result": task}))
            bad = subprocess.run(["python3", str(CHECK), d], capture_output=True, text=True)
            self.assertNotEqual(bad.returncode, 0)
            (p / "get.json").write_text(json.dumps({"result": files["invoke.json"]["task"] | {"id": "task-1"}}))
            (p / "substrate-reset.txt").unlink()
            bad = subprocess.run(["python3", str(CHECK), d], capture_output=True, text=True)
            self.assertNotEqual(bad.returncode, 0)
            (p / "substrate-reset.txt").write_text("M7 Actors and ActorTemplates absent\n")
            (p / "probe.json").write_text(json.dumps(probe | {"template": "m7-readiness-prior"}))
            bad = subprocess.run(["python3", str(CHECK), d], capture_output=True, text=True)
            self.assertNotEqual(bad.returncode, 0)
            (p / "probe.json").write_text(json.dumps(probe | {"time": "2026-12-17T13:59:00Z"}))
            bad = subprocess.run(["python3", str(CHECK), d], capture_output=True, text=True)
            self.assertNotEqual(bad.returncode, 0)
            (p / "probe.json").write_text(json.dumps(probe | {"boundary": "2026-12-17T13:00:00Z"}))
            bad = subprocess.run(["python3", str(CHECK), d], capture_output=True, text=True)
            self.assertNotEqual(bad.returncode, 0)
            (p / "probe.json").write_text(json.dumps(probe | {"err": "unrelated error"}))
            bad = subprocess.run(["python3", str(CHECK), d], capture_output=True, text=True)
            self.assertNotEqual(bad.returncode, 0)
            bad_optimized = subprocess.run(["python3", "-O", str(CHECK), d], capture_output=True, text=True)
            self.assertNotEqual(bad_optimized.returncode, 0)


if __name__ == "__main__":
    unittest.main()
