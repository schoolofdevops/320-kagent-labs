import importlib.util
import json
import unittest
from copy import deepcopy
from pathlib import Path

PATH = Path(__file__).resolve().parents[2] / "platform/m13/managed/correlation.py"
correlation = None
if PATH.exists():
    spec = importlib.util.spec_from_file_location("m13_correlation", PATH)
    correlation = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(correlation)


def part(kind, data):
    return {"metadata": {"kagent.dev/a2a/part-type": kind}, "data": data}


def task(stage, nonce):
    record = {"release": "42", "principal": stage,
              "status": "denied" if stage == "parent" else "allowed", "nonce": nonce}
    response = ({"isError": True, "error": "Tool execution failed. Details: " + json.dumps(record)}
                if stage == "parent" else {"output": json.dumps(record)})
    parts = []
    if stage == "parent":
        parts += [part("function_call", {"id": "transfer", "name": "transfer_to_agent",
                                        "args": {"agent_name": "reviewer"}}),
                  part("function_response", {"id": "transfer", "name": "transfer_to_agent"})]
    parts += [part("function_call", {"id": "lookup", "name": "lookup_release",
                                     "args": {"release": "42", "nonce": nonce}}),
              part("function_response", {"id": "lookup", "name": "lookup_release",
                                         "response": response})]
    return {"id": stage, "contextId": "session", "status": {"state": "TASK_STATE_COMPLETED"},
            "artifacts": [{"parts": parts}]}, record


def log(*records):
    return "\n".join("tool receipt " + json.dumps(record) for record in records)


class CorrelationTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(correlation, "correlation module missing")

    def test_current_and_cumulative_receipts(self):
        parent, p = task("parent", "a" * 32)
        remote, r = task("remote", "b" * 32)
        self.assertEqual(correlation.validate_current(parent, "session", "parent", "parent"), p)
        self.assertEqual(correlation.validate_current(remote, "session", "remote", "remote"), r)
        self.assertTrue(correlation.validate_stage_observations(log(p), "parent", [p]))
        self.assertTrue(correlation.validate_stage_observations(log(p, r), "remote", [p, r]))
        for text, stage, records in [(log(p, p), "remote", [p, p]),
                                     (log(r, p), "remote", [p, r]),
                                     (log(p), "remote", [p, r]),
                                     (log(p, r), "parent", [p, r])]:
            with self.assertRaises(ValueError):
                correlation.validate_stage_observations(text, stage, records)

    def test_rejects_stale_swapped_and_missing_typed_evidence(self):
        parent, _ = task("parent", "a" * 32)
        remote, _ = task("remote", "b" * 32)
        stale = deepcopy(parent)
        stale["artifacts"][0]["parts"][-2]["data"]["args"]["nonce"] = "c" * 32
        missing = deepcopy(parent)
        missing["artifacts"][0]["parts"].pop()
        for value, stage, ident in [(stale, "parent", "parent"), (missing, "parent", "parent"),
                                    (remote, "parent", "remote"), (parent, "parent", "other")]:
            with self.assertRaises(ValueError):
                correlation.validate_current(value, "session", ident, stage)

    def test_unrelated_reordered_artifacts_are_allowed(self):
        value, record = task("remote", "b" * 32)
        value["artifacts"].insert(0, {"parts": [{"text": "unrelated"}]})
        self.assertEqual(correlation.validate_current(value, "session", "remote", "remote"), record)

    def test_reversed_relevant_artifacts_and_parts(self):
        for stage in ("parent", "remote"):
            value, record = task(stage, "a" * 32)
            parts = value["artifacts"][0]["parts"]
            value["artifacts"] = [{"parts": [p]} for p in reversed(parts)]
            self.assertEqual(correlation.validate_current(value, "session", stage, stage), record)
            value["artifacts"] = [{"parts": list(reversed(parts))}]
            self.assertEqual(correlation.validate_current(value, "session", stage, stage), record)

    def test_rejects_duplicate_mismatched_and_wrong_transfer(self):
        value, _ = task("parent", "a" * 32)
        duplicate = deepcopy(value)
        duplicate["artifacts"][0]["parts"].append(deepcopy(duplicate["artifacts"][0]["parts"][0]))
        mismatch = deepcopy(value)
        mismatch["artifacts"][0]["parts"][-1]["data"]["id"] = "stale"
        transfer = deepcopy(value)
        transfer["artifacts"][0]["parts"][0]["data"]["args"]["agent_name"] = "other"
        repeated_id = deepcopy(value)
        for p in repeated_id["artifacts"][0]["parts"][-2:]:
            p["data"]["id"] = "transfer"
        for bad in (duplicate, mismatch, transfer, repeated_id):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                correlation.validate_current(bad, "session", "parent", "parent")
