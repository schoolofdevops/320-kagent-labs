import json
import subprocess
import tempfile
import unittest
from pathlib import Path


VERIFY = Path(__file__).resolve().parents[1] / "platform/m19/verify.py"


class VerifyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")
        commits = []
        for i, enabled in enumerate((True, False, True)):
            (self.repo / "agent.json").write_text(json.dumps({"lookup_release": enabled}))
            self.git("add", "agent.json")
            self.git("commit", "-qm", str(i))
            commits.append(self.git("rev-parse", "HEAD").strip())
        self.stages = []
        self.receipts = []
        for i, stage in enumerate(("baseline", "regression", "rollback")):
            self.stages.append(dict(stage=stage, commit=commits[i], enabled=i != 1,
                                    revision=f"revision-{i}", session_id=f"session-{i}",
                                    task_id=f"task-{i}", initial_pin=f"revision-{i}",
                                    final_pin=f"revision-{i}", live_enabled=i != 1))
            parts = []
            if i != 1:
                nonce = f"{i + 1:032x}"
                record = dict(release="42", nonce=nonce, mode="fast", status="ok", result_count=1)
                call = dict(id="call_m15_" + nonce, name="lookup_release",
                            args=dict(release="42", nonce=nonce, mode="fast"))
                response = dict(id=call["id"], name="lookup_release",
                                response={"output": json.dumps(record)})
                parts = [dict(data=call, metadata={"kagent.dev/a2a/part-type": "function_call"}),
                         dict(data=response, metadata={"kagent.dev/a2a/part-type": "function_response"}),
                         dict(text="Received lookup record: " + json.dumps(response["response"]))]
                self.receipts.append(record)
            else:
                parts = [dict(text="No lookup tool was offered.")]
            task = dict(id=f"task-{i}", contextId=f"session-{i}",
                        status={"state": "TASK_STATE_COMPLETED"}, artifacts=[dict(parts=parts)])
            self.write(f"{stage}-task.json", task)
        self.write("stages.json", self.stages)
        self.write("receipts.json", self.receipts)
        self.write("journal.json", dict(objects=[], sessions=[], pending=None))

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                              text=True, capture_output=True).stdout

    def write(self, name, value):
        (self.root / name).write_text(json.dumps(value))

    def verify(self):
        return subprocess.run(["python3", "-B", str(VERIFY), str(self.root)],
                              text=True, capture_output=True)

    def test_valid_evidence(self):
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_rejects_tampering(self):
        cases = [
            ("wrong enabled", lambda: self.stages[1].update(enabled=True), "stages.json", lambda: self.stages),
            ("abbreviated commit", lambda: self.stages[0].update(commit=self.stages[0]["commit"][:8]), "stages.json", lambda: self.stages),
            ("nonadjacent commit", lambda: self.stages[1].update(commit=self.stages[2]["commit"]), "stages.json", lambda: self.stages),
            ("changed old pin", lambda: self.stages[0].update(final_pin="different"), "stages.json", lambda: self.stages),
            ("same adjacent revision", lambda: self.stages[1].update(revision=self.stages[0]["revision"], initial_pin=self.stages[0]["revision"], final_pin=self.stages[0]["revision"]), "stages.json", lambda: self.stages),
            ("same session", lambda: self.stages[1].update(session_id=self.stages[0]["session_id"]), "stages.json", lambda: self.stages),
            ("same task", lambda: self.stages[1].update(task_id=self.stages[0]["task_id"]), "stages.json", lambda: self.stages),
            ("missing receipt", lambda: self.receipts.pop(), "receipts.json", lambda: self.receipts),
            ("extra receipt", lambda: self.receipts.append(dict(self.receipts[0])), "receipts.json", lambda: self.receipts),
            ("wrong count", lambda: self.receipts[0].update(result_count=2), "receipts.json", lambda: self.receipts),
            ("dirty journal", lambda: None, "journal.json", lambda: dict(objects=[], sessions=[], pending={"type": "session"})),
        ]
        for label, mutate, filename, value in cases:
            with self.subTest(label=label):
                original_stages = json.loads(json.dumps(self.stages))
                original_receipts = json.loads(json.dumps(self.receipts))
                original_file = (self.root / filename).read_text()
                mutate()
                self.write(filename, value())
                result = self.verify()
                self.assertNotEqual(result.returncode, 0, label)
                self.assertIn("Verification failed:", result.stderr)
                self.stages, self.receipts = original_stages, original_receipts
                (self.root / filename).write_text(original_file)

    def test_rejects_task_and_git_tampering(self):
        task_path = self.root / "regression-task.json"
        original = task_path.read_text()
        task = json.loads(original)
        task["artifacts"][0]["parts"][0]["text"] = "No lookup tool was offered. (maybe)"
        task_path.write_text(json.dumps(task))
        self.assertNotEqual(self.verify().returncode, 0)
        task_path.write_text(original)
        (self.repo / "other").write_text("not reverted")
        self.git("add", "other")
        self.git("commit", "-qm", "extra")
        self.stages[2]["commit"] = self.git("rev-parse", "HEAD").strip()
        self.write("stages.json", self.stages)
        self.assertNotEqual(self.verify().returncode, 0)

    def test_baseline_and_rollback_revisions_may_match(self):
        self.stages[2]["revision"] = self.stages[0]["revision"]
        self.stages[2]["initial_pin"] = self.stages[0]["revision"]
        self.stages[2]["final_pin"] = self.stages[0]["revision"]
        self.write("stages.json", self.stages)
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_rejects_wrong_git_configuration(self):
        (self.repo / "agent.json").write_text(json.dumps({"lookup_release": False}))
        self.git("add", "agent.json")
        self.git("commit", "-qm", "wrong")
        self.stages[2]["commit"] = self.git("rev-parse", "HEAD").strip()
        self.write("stages.json", self.stages)
        result = self.verify()
        self.assertNotEqual(result.returncode, 0)

    def test_rejects_changed_final_answer(self):
        path = self.root / "baseline-task.json"
        task = json.loads(path.read_text())
        task["artifacts"][0]["parts"][2]["text"] = "Received lookup record: {}"
        self.write(path.name, task)
        self.assertNotEqual(self.verify().returncode, 0)

    def test_rejects_boolean_result_count_in_tool_response(self):
        path = self.root / "baseline-task.json"
        task = json.loads(path.read_text())
        parts = task["artifacts"][0]["parts"]
        payload = parts[1]["data"]["response"]
        record = json.loads(payload["output"])
        record["result_count"] = True
        payload["output"] = json.dumps(record)
        parts[2]["text"] = "Received lookup record: " + json.dumps(payload)
        self.write(path.name, task)
        self.assertNotEqual(self.verify().returncode, 0)

    def test_rejects_missing_or_mismatched_initial_pin_and_live_enabled(self):
        for field, value in (("initial_pin", None), ("initial_pin", "wrong"),
                             ("live_enabled", None), ("live_enabled", False),
                             ("live_enabled", 1)):
            with self.subTest(field=field, value=value):
                original = dict(self.stages[0])
                if value is None:
                    del self.stages[0][field]
                else:
                    self.stages[0][field] = value
                self.write("stages.json", self.stages)
                result = self.verify()
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.stages[0] = original


if __name__ == "__main__":
    unittest.main()
