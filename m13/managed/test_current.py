"""Current-task evidence must not be inferred from history."""
import copy
import importlib.util
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "platform/m13/managed"
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location("m13_current", ROOT / "run.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def part(kind, data):
    return {"metadata": {"kagent.dev/a2a/part-type": kind}, "data": data}


def task(parent):
    principal, status = ("parent", "denied") if parent else ("remote", "allowed")
    nonce = ("a" if parent else "b") * 32
    record = {"principal": principal, "release": "42", "status": status, "nonce": nonce}
    response = ({"error": "Tool execution failed. Details: " + json.dumps(record), "isError": True}
                if parent else {"output": json.dumps(record)})
    parts = [part("function_call", {"id": "c", "name": "lookup_release", "args": {"release": "42", "nonce": nonce}}),
             part("function_response", {"id": "c", "name": "lookup_release", "response": response})]
    if parent:
        parts = [part("function_call", {"id": "t", "name": "transfer_to_agent", "args": {"agent_name": "reviewer"}}),
                 part("function_response", {"id": "t", "name": "transfer_to_agent"})] + parts
    return {"id": "task", "contextId": "session", "status": {"state": "TASK_STATE_COMPLETED"},
            "artifacts": [{"parts": [p]} for p in parts]}


class CurrentTests(unittest.TestCase):
    def test_cluster_anchor_rejects_recreated_cluster(self):
        self.assertTrue(hasattr(runner, "validate_anchor"), "M12 cluster anchor check missing")
        anchor = {"context": "kind-disposable", "clusterUID": "old",
                  "run": "m12-0123456789abcdef", "user": "m12-0123456789abcdef@example.invalid"}
        runner.validate_anchor(anchor, "kind-disposable", "old")
        with self.assertRaises(ValueError):
            runner.validate_anchor(anchor, "kind-disposable", "new")
        with self.assertRaises(ValueError):
            runner.validate_anchor(anchor, "kind-other", "old")

    def test_exact_current_parts_and_mismatches(self):
        self.assertTrue(hasattr(runner, "validate_current"), "current artifact validation missing")
        for parent in (True, False):
            valid = task(parent)
            runner.validate_current(valid, "session", "task", "parent" if parent else "remote")
            broken = copy.deepcopy(valid)
            broken["artifacts"][-1]["parts"][0]["data"]["id"] = "other"
            with self.assertRaises(ValueError):
                runner.validate_current(broken, "session", "task", "parent" if parent else "remote")
            broken = copy.deepcopy(valid)
            broken["artifacts"] = []
            broken["history"] = valid["artifacts"]
            with self.assertRaises(ValueError):
                runner.validate_current(broken, "session", "task", "parent" if parent else "remote")
        bad = task(False)
        bad["artifacts"].insert(0, task(True)["artifacts"][0])
        with self.assertRaises(ValueError):
            runner.validate_current(bad, "session", "task", "remote")

    def test_parent_receipt_must_precede_remote(self):
        self.assertTrue(hasattr(runner, "validate_stage_observations"))
        parent_record = {"principal": "parent", "release": "42", "status": "denied", "nonce": "a" * 32}
        remote_record = {"principal": "remote", "release": "42", "status": "allowed", "nonce": "b" * 32}
        parent = "tool receipt " + json.dumps(parent_record) + "\n"
        remote = "tool receipt " + json.dumps(remote_record) + "\n"
        runner.validate_stage_observations(parent, "parent", [parent_record])
        runner.validate_stage_observations(parent + remote, "remote", [parent_record, remote_record])
        with self.assertRaises(ValueError):
            runner.validate_stage_observations(parent + remote, "parent", [parent_record])


if __name__ == "__main__":
    unittest.main()
