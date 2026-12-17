"""Offline contract tests for the managed M19 runner."""
import importlib.util
import json
import tempfile
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

RUN = Path(__file__).resolve().parents[1] / "platform" / "m19" / "run.py"


def load():
    if not RUN.exists():
        raise AssertionError("M19 runner has not been implemented")
    spec = importlib.util.spec_from_file_location("m19_run", RUN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RunnerTests(unittest.TestCase):
    def test_task_text_requires_real_nested_lookup_record(self):
        run = load()
        record = {"mode": "fast", "nonce": "a" * 32, "release": "42",
                  "result_count": 1, "status": "ok"}
        text = "Received lookup record: " + json.dumps({"output": json.dumps(record)})
        task = {"artifacts": [{"parts": [{"text": text}]}]}
        self.assertEqual(run.task_nonce(task, True), "a" * 32)
        with self.assertRaises(ValueError):
            run.task_nonce({"artifacts": [{"parts": [{"text": "Received lookup record"}]}]}, True)
        self.assertIsNone(run.task_nonce(
            {"artifacts": [{"parts": [{"text": "No lookup tool was offered."}]}]}, False))
        with self.assertRaises(ValueError):
            run.task_nonce(task, False)

    def test_patch_tests_identity_and_resource_version(self):
        run = load()
        agent = {"metadata": {"name": "m15-x", "namespace": "kagent", "uid": "uid",
                              "resourceVersion": "17", "labels": {"m15-run": "m15-x"}},
                 "spec": {"template": {"inline": {"tools": [{"old": True}]}}}}
        patch = run.tool_patch(agent, "m15-x", "uid", [])
        self.assertEqual(patch[:3], [
            {"op": "test", "path": "/metadata/uid", "value": "uid"},
            {"op": "test", "path": "/metadata/labels/m15-run", "value": "m15-x"},
            {"op": "test", "path": "/metadata/resourceVersion", "value": "17"}])
        self.assertEqual(patch[-1], {"op": "replace", "path": "/spec/template/inline/tools", "value": []})
        agent["metadata"]["uid"] = "other"
        with self.assertRaises(ValueError):
            run.tool_patch(agent, "m15-x", "uid", [])

    def test_receipts_are_complete_and_match_both_unique_nonces(self):
        run = load()
        def receipt(nonce):
            return {"release": "42", "mode": "fast", "status": "ok",
                    "result_count": 1, "nonce": nonce}
        first, second = "a" * 32, "b" * 32
        logs = "\n".join(json.dumps(receipt(n)) for n in (first, second))
        self.assertEqual(len(run.parse_receipts(logs, [first, second])), 2)
        with self.assertRaises(ValueError):
            run.parse_receipts(logs + "\n" + json.dumps(receipt(first)), [first, second])
        with self.assertRaises(ValueError):
            run.parse_receipts(logs, [first, first])

    def test_pin_and_revision_checks_reject_stale_state(self):
        run = load()
        agent = {"status": {"desiredRevision": "new", "latestSuccessfulRevision": "new",
                            "conditions": [{"type": "Ready", "status": "True"}]},
                 "spec": {"template": {"inline": {"tools": []}}}}
        self.assertTrue(run.reconciled(agent, [], "old"))
        self.assertFalse(run.reconciled(agent, [], "new"))
        agent["status"]["conditions"][0]["status"] = "False"
        self.assertFalse(run.reconciled(agent, [], "old"))

    def test_boolean_count_is_not_a_lookup_result_count(self):
        run = load()
        record = {"mode": "fast", "nonce": "a" * 32, "release": "42",
                  "result_count": True, "status": "ok"}
        text = "Received lookup record: " + json.dumps({"output": json.dumps(record)})
        with self.assertRaises(ValueError):
            run.task_nonce({"artifacts": [{"parts": [{"text": text}]}]}, True)
        second = dict(record, nonce="b" * 32, result_count=1)
        with self.assertRaises(ValueError):
            run.parse_receipts("\n".join(map(json.dumps, [record, second])),
                               [record["nonce"], second["nonce"]])

    def test_reconcile_returns_observed_live_tools(self):
        run = load()
        agent = {"status": {"desiredRevision": "r1", "latestSuccessfulRevision": "r1",
                            "conditions": [{"type": "Ready", "status": "True"}]},
                 "spec": {"template": {"inline": {"tools": [{"mcp": "lookup"}]}}}}
        with mock.patch.object(run, "agent_get", return_value=agent):
            self.assertEqual(run.reconcile(object(), [{"mcp": "lookup"}], None), ("r1", True))

    def test_evidence_directory_locked_without_creating_a_file(self):
        run = load()
        with tempfile.TemporaryDirectory() as directory:
            with run.evidence_lock(directory):
                self.assertEqual(list(Path(directory).iterdir()), [])
                with self.assertRaises((BlockingIOError, OSError)):
                    with run.evidence_lock(directory):
                        pass
            (Path(directory) / "existing").touch()
            with self.assertRaises(ValueError):
                with run.evidence_lock(directory):
                    pass

    def test_experiment_rejects_reused_task_id(self):
        run = load()
        history = types.SimpleNamespace(revisions=lambda repo: iter([
            ("baseline", "a", True), ("regression", "b", False), ("rollback", "c", True)]))
        rt = types.SimpleNamespace(agent="m15-" + "a" * 16)
        rt.create_session = mock.Mock(side_effect=["one", "two", "three"])
        record = {"mode": "fast", "nonce": "a" * 32, "release": "42",
                  "result_count": 1, "status": "ok"}
        success = {"id": "same", "artifacts": [{"parts": [{"text":
            "Received lookup record: " + json.dumps({"output": json.dumps(record)})}]}]}
        regression = {"id": "same", "artifacts": [{"parts": [{"text": "No lookup tool was offered."}]}]}
        rt.send = mock.Mock(side_effect=[success, regression, AssertionError("reused task id accepted")])
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.dict(sys.modules, {"history": history}), \
                mock.patch.object(run, "reconcile", side_effect=[("r1", True), ("r2", False), ("r3", True)]), \
                mock.patch.object(run, "session_pin", side_effect=["r1", "r2", "r3"]):
            with self.assertRaisesRegex(ValueError, "task"):
                run.experiment(rt, Path(directory))

    def test_experiment_drives_git_stages_and_rechecks_pins(self):
        run = load()
        spec = importlib.util.spec_from_file_location("history", RUN.parent / "history.py")
        history = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(history)
        rt = types.SimpleNamespace(agent="m15-" + "a" * 16)
        rt.create_session = mock.Mock(side_effect=["one", "two", "three"])
        nonces = ["a" * 32, "b" * 32]
        records = [{"mode": "fast", "nonce": n, "release": "42",
                    "result_count": 1, "status": "ok"} for n in nonces]
        def success(task_id, record):
            return {"id": task_id, "artifacts": [{"parts": [{"text":
                    "Received lookup record: " + json.dumps({"output": json.dumps(record)})}]}]}
        rt.send = mock.Mock(side_effect=[success("t1", records[0]),
            {"id": "t2", "artifacts": [{"parts": [{"text": "No lookup tool was offered."}]}]},
            success("t3", records[1])])
        rt.logs = mock.Mock(return_value="\n".join(map(json.dumps, records)))
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.dict(sys.modules, {"history": history}), \
                mock.patch.object(run, "reconcile", side_effect=[("r1", True), ("r2", False), ("r1", True)]) as reconcile, \
                mock.patch.object(run, "session_pin", side_effect=["r1", "r2", "r1", "r1", "r2", "r1"]) as pin:
            out = Path(directory)
            run.experiment(rt, out)
            stages = json.loads((out / "stages.json").read_text())
            self.assertEqual([s["enabled"] for s in stages], [True, False, True])
            self.assertEqual([s["live_enabled"] for s in stages], [True, False, True])
            self.assertEqual([s["initial_pin"] for s in stages], ["r1", "r2", "r1"])
            self.assertEqual([s["final_pin"] for s in stages], ["r1", "r2", "r1"])
            self.assertEqual([history.read(out / "repo", s["commit"]) for s in stages], [True, False, True])
            self.assertEqual(len(json.loads((out / "receipts.json").read_text())), 2)
            self.assertEqual(pin.call_count, 6)
            self.assertEqual(reconcile.call_args_list[1].args[1], [])
            self.assertEqual([call.args[1] for call in rt.send.call_args_list],
                             ["Look up release 42. mode=fast"] * 3)


if __name__ == "__main__":
    unittest.main()
