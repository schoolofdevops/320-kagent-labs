import copy
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1] / "platform/m14"
sys.path.insert(0, str(ROOT))
from external import Ledger


class VerifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name)
        self.operation = "a" * 32
        ledger = Ledger(self.path / "external.sqlite")
        ledger.apply(self.operation)
        state = ledger.read()
        self.data = {
            "source_session": "source", "fork_session": "fork",
            "checkpoint": {"id": "checkpoint-id", "name": "checkpoint-name"},
            "external": {"operation_id": self.operation,
                         "before": {"latest": None, "update_count": 0},
                         "after": state, "after_fork": state, "final": state},
            "turns": [],
        }
        self.checkpoint = {
            "session_id": "source", "head_task_id": "task-1",
            "checkpoint_id": "12345678-1234-1234-1234-123456789abc",
            "name": "checkpoint-name", "phase": "cleaned",
            "tag": {"name": "checkpoint-12345678-1234-1234-1234-123456789abc",
                    "uid": "tag-uid", "atespace": "space"},
            "forks": [{"id": "fork", "phase": "deleted"}],
        }
        self.data["checkpoint"]["id"] = self.checkpoint["checkpoint_id"]
        self.logs = []
        for i, (sid, action, value) in enumerate([
            ("source", "WRITE baseline", "baseline"),
            ("source", "READ", "baseline"), ("fork", "READ", "baseline"),
            ("source", "WRITE source", "source"), ("fork", "WRITE fork", "fork"),
            ("source", "READ", "source"), ("fork", "READ", "fork"),
        ], 1):
            nonce = f"{i:032x}"
            verb = action.split()[0]
            command = (f"printf '%s' '{value}' > /data/workspace/m14-marker && "
                       f"printf 'M14 {nonce} {value}'" if verb == "WRITE" else
                       f"v=$(cat /data/workspace/m14-marker) || exit 1; "
                       f"case \"$v\" in baseline|source|fork) printf 'M14 {nonce} %s' \"$v\";; "
                       "*) exit 1;; esac")
            receipt = {"event": "tool_result", "operation": nonce, "success": True,
                       "action": verb, "value": value}
            self.logs.extend([{"event": "tool_use", "operation": nonce, "action": verb},
                              receipt.copy()])
            self.data["turns"].append({
                "session_id": sid, "prompt": f"M14 {nonce} {action}",
                "task": {"id": f"task-{i}", "contextId": sid,
                         "status": {"state": "TASK_STATE_COMPLETED"},
                         "artifacts": [{"parts": [{"text": f"M14 {nonce} {value}"},
                             {"metadata": {"kagent.dev/a2a/part-type": "function_call"},
                              "data": {"id": "m14_" + nonce, "name": "Bash",
                                       "args": {"command": command}}},
                             {"metadata": {"kagent.dev/a2a/part-type": "function_response"},
                              "data": {"id": "m14_" + nonce, "name": "Bash",
                                       "response": {"result": f"M14 {nonce} {value}"}}}]}]},
                "receipt": receipt,
            })

    def verify(self):
        (self.path / "run.json").write_text(json.dumps(self.data))
        (self.path / "checkpoint.json").write_text(json.dumps(self.checkpoint))
        (self.path / "fixture.log").write_text("\n".join(map(json.dumps, self.logs)))
        return subprocess.run([sys.executable, str(ROOT / "verify.py"), str(self.path)],
                              capture_output=True, text=True)

    def test_valid_evidence_produces_comparison(self):
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stderr)
        for text in ("source", "fork", "baseline", "1", self.operation):
            self.assertIn(text, result.stdout)

    def test_mutations_are_rejected(self):
        original = copy.deepcopy(self.data)
        mutations = [
            lambda d: d["turns"].__setitem__(1, copy.deepcopy(d["turns"][0])),
            lambda d: d["turns"][1]["task"].__setitem__("id", d["turns"][0]["task"]["id"]),
            lambda d: d["turns"][1]["task"]["artifacts"][0]["parts"][0].__setitem__("text", "stale"),
            lambda d: d["turns"][2]["receipt"].__setitem__("success", False),
            lambda d: d["turns"][2]["task"].__setitem__("contextId", "source"),
            lambda d: d["turns"][3].__setitem__("prompt", d["turns"][3]["prompt"].replace("WRITE source", "READ")),
            lambda d: d["external"]["after_fork"].__setitem__("update_count", 2),
            lambda d: d.__setitem__("fork_session", "source"),
        ]
        for mutate in mutations:
            with self.subTest(mutation=mutate):
                self.data = copy.deepcopy(original)
                mutate(self.data)
                self.assertNotEqual(self.verify().returncode, 0)

    def test_changed_receiver_is_rejected(self):
        Ledger.open_existing(self.path / "external.sqlite").apply("another")
        self.assertNotEqual(self.verify().returncode, 0)

    def test_raw_log_is_required_and_correlated(self):
        original = copy.deepcopy(self.logs)
        for logs in (original[:-1], original + [original[1]],
                     [dict(item, value="fork") if i == 1 else item
                      for i, item in enumerate(original)]):
            with self.subTest(logs=logs):
                self.logs = logs
                self.assertNotEqual(self.verify().returncode, 0)

    def test_mixed_text_and_data_is_rejected(self):
        part = self.data["turns"][0]["task"]["artifacts"][0]["parts"][0]
        part["data"] = {"unexpected": True}
        self.assertNotEqual(self.verify().returncode, 0)

    def test_missing_receiver_does_not_create_database(self):
        (self.path / "external.sqlite").unlink()
        self.assertNotEqual(self.verify().returncode, 0)
        self.assertFalse((self.path / "external.sqlite").exists())

    def test_checkpoint_mismatches_are_rejected(self):
        original = copy.deepcopy(self.checkpoint)
        for mutate in (
            lambda c: c.__setitem__("checkpoint_id", "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"),
            lambda c: c.__setitem__("name", "other"),
            lambda c: c.__setitem__("session_id", "other"),
            lambda c: c.__setitem__("head_task_id", "stale"),
            lambda c: c["forks"][0].__setitem__("id", "unrelated"),
            lambda c: c["forks"][0].__setitem__("phase", "adopted"),
            lambda c: c["forks"].append(copy.deepcopy(c["forks"][0])),
            lambda c: c.__setitem__("phase", "ready"),
            lambda c: c["tag"].__setitem__("name", "checkpoint-other"),
            lambda c: c["tag"].__setitem__("uid", ""),
            lambda c: c["tag"].__setitem__("atespace", ""),
        ):
            with self.subTest(mutation=mutate):
                self.checkpoint = copy.deepcopy(original)
                mutate(self.checkpoint)
                self.assertNotEqual(self.verify().returncode, 0)

    def test_changed_run_checkpoint_and_fork_are_rejected(self):
        self.data["checkpoint"]["id"] = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        self.assertNotEqual(self.verify().returncode, 0)
        self.data["checkpoint"]["id"] = self.checkpoint["checkpoint_id"]
        self.data["fork_session"] = "unrelated"
        for turn in self.data["turns"]:
            if turn["session_id"] == "fork":
                turn["session_id"] = "unrelated"
                turn["task"]["contextId"] = "unrelated"
        self.assertNotEqual(self.verify().returncode, 0)

    def test_active_sentinel_is_rejected(self):
        (self.path / "checkpoint-active.json").write_text("{}")
        self.assertNotEqual(self.verify().returncode, 0)

    def test_missing_checkpoint_is_rejected(self):
        (self.path / "run.json").write_text(json.dumps(self.data))
        result = subprocess.run([sys.executable, str(ROOT / "verify.py"), str(self.path)],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)

    def test_invalid_json_is_rejected(self):
        (self.path / "run.json").write_text("{")
        result = subprocess.run([sys.executable, str(ROOT / "verify.py"), str(self.path)],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
