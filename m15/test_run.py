import importlib.util
import json
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "platform/m15"
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location("m15_run", ROOT / "run.py")
run = importlib.util.module_from_spec(spec)
if (ROOT / "run.py").exists():
    spec.loader.exec_module(run)


class FakeRuntime:
    agent = "m15-0123456789abcdef"
    base = ["kubectl", "--context", "isolated"]
    objects = [{"kind": "Deployment", "name": agent, "uid": "deploy-uid"}]

    def __init__(self):
        self.sessions = []
        self.records = []

    def create_session(self):
        sid = "session-" + str(len(self.sessions) + 1)
        self.sessions.append(sid)
        return sid

    def logs(self, container):
        if container == "fixture":
            return "fixture evidence\n"
        return "\n".join(json.dumps(r) for r in self.records) + "\n"


def invoke(rt, sid, prompt):
    mode = prompt.rsplit("=", 1)[1]
    task = {"id": "task-" + sid, "contextId": sid,
            "status": {"state": "TASK_STATE_COMPLETED"}}
    span = {"trace_id": "a" * 32, "duration_ns": 100}
    for name in ("execute_tool lookup_release", "a2a.request"):
        rt.records.append({"name": name, "trace_id": span["trace_id"],
                           "attributes": {"a2a.task.id": task["id"]}})
    return task, span


class RunTests(unittest.TestCase):
    def test_core_fresh_sessions_capture_and_final_logs(self):
        rt = FakeRuntime()
        with tempfile.TemporaryDirectory() as tmp, patch.object(run.gateway, "invoke", side_effect=invoke):
            run.capture(rt, Path(tmp), optional=False, timeout=0)
            manifest = json.loads((Path(tmp) / "capture.json").read_text())
            self.assertEqual([m["mode"] for m in manifest["modes"]], ["fast", "slow", "empty"])
            self.assertEqual(len(set(rt.sessions)), 3)
            for mode in ("fast", "slow", "empty"):
                self.assertTrue((Path(tmp) / (mode + "-task.json")).exists())
                self.assertTrue((Path(tmp) / (mode + "-caller.json")).exists())
            self.assertIn("fixture evidence", (Path(tmp) / "fixture.log").read_text())
            self.assertIn("task-session-3", (Path(tmp) / "collector.log").read_text())

    def test_missing_export_fails_and_retains_both_logs(self):
        rt = FakeRuntime()
        def no_export(rt, sid, prompt):
            return {"id": "task", "contextId": sid}, {"trace_id": "a" * 32, "duration_ns": 1}
        with tempfile.TemporaryDirectory() as tmp, patch.object(run.gateway, "invoke", side_effect=no_export):
            with self.assertRaisesRegex(RuntimeError, "export"):
                run.capture(rt, Path(tmp), optional=False, timeout=0)
            self.assertTrue((Path(tmp) / "fast-task.json").exists())
            self.assertTrue((Path(tmp) / "collector.log").exists())
            self.assertTrue((Path(tmp) / "fixture.log").exists())
            self.assertFalse((Path(tmp) / "capture.json").exists())

    def test_optional_needs_matching_rejection_after_fail(self):
        rt = FakeRuntime()
        def optional_invoke(rt, sid, prompt):
            result = invoke(rt, sid, prompt)
            if prompt.endswith("slow"):
                rt.records[-2:] = [{"event": "export_rejected", "http_status": 503,
                                    "spans": [{"task_id": result[0]["id"],
                                               "trace_id": result[1]["trace_id"],
                                               "name": "execute_tool lookup_release",
                                               "call_id": "call-1", "span_id": "span-1"}]}]
            return result
        with tempfile.TemporaryDirectory() as tmp, patch.object(run.gateway, "invoke", side_effect=optional_invoke), \
                patch.object(run, "reject_exports") as reject:
            run.capture(rt, Path(tmp), optional=True, timeout=0)
            manifest = json.loads((Path(tmp) / "capture.json").read_text())
            self.assertEqual([m["mode"] for m in manifest["modes"]], ["fail", "slow"])
            reject.assert_called_once_with(rt)

    def test_optional_reject_must_match_task(self):
        rt = FakeRuntime()
        with tempfile.TemporaryDirectory() as tmp, patch.object(run.gateway, "invoke", side_effect=invoke), \
                patch.object(run, "reject_exports"):
            with self.assertRaisesRegex(RuntimeError, "export"):
                run.capture(rt, Path(tmp), optional=True, timeout=0)
            self.assertTrue((Path(tmp) / "fixture.log").exists())

    def test_normal_gate_waits_for_both_spans_matching_task_and_caller_trace(self):
        task, trace = "task", "a" * 32
        def span(name, task_id=task, trace_id=trace):
            return {"name": name, "trace_id": trace_id, "attributes": {"a2a.task.id": task_id}}
        def text(*records):
            return "\n".join(json.dumps(record) for record in records)
        earlier = span("HTTP POST")
        tool = span("execute_tool lookup_release")
        request = span("a2a.request")
        for records in ((earlier,), (earlier, tool), (earlier, request),
                        (tool, span("a2a.request", task_id="other")),
                        (tool, span("a2a.request", trace_id="b" * 32))):
            self.assertFalse(run._has_export(text(*records), task, trace, False))
        self.assertTrue(run._has_export(text(earlier, tool, request), task, trace, False))

    def test_rejection_gate_requires_503_task_and_trace_in_same_event(self):
        task, trace = "task", "a" * 32
        span = {"task_id": task, "trace_id": trace, "name": "execute_tool lookup_release",
                "call_id": "call-1", "span_id": "span-1"}
        event = {"event": "export_rejected", "http_status": 503, "spans": [span]}
        for changed in ({"http_status": None}, {"http_status": "503"},
                        {"http_status": 500}, {"spans": []},
                        {"spans": [{**span, "call_id": ""}]},
                        {"spans": [{**span, "name": "a2a.request"}]},
                        {"spans": [{**span, "task_id": "other"},
                                   {**span, "trace_id": "b" * 32}]}):
            self.assertFalse(run._has_export(json.dumps({**event, **changed}), task, trace, True))
        self.assertTrue(run._has_export(json.dumps(event), task, trace, True))

    def test_cli_passes_arguments_to_runtime(self):
        rt = FakeRuntime()
        @contextmanager
        def managed(*args):
            self.assertEqual(args, ("config", "context", "anchor", "evidence", 18115))
            yield rt
        with patch.object(run.runtime, "runtime", side_effect=managed), \
                patch.object(run, "capture") as capture:
            run.main(["config", "context", "evidence", "--anchor", "anchor",
                      "--port", "18115", "--optional"])
            capture.assert_called_once_with(rt, Path("evidence"), optional=True)

    def test_reject_requires_owned_deployment_and_pod_chain(self):
        rt = FakeRuntime()
        name = rt.agent
        deploy = {"metadata": {"name": name, "namespace": "kagent", "uid": "deploy-uid",
                               "labels": {"m15-run": name}}}
        pod = {"metadata": {"name": "pod-1", "namespace": "kagent", "uid": "pod-uid",
                            "labels": {"m15-run": name},
                            "ownerReferences": [{"kind": "ReplicaSet", "name": "rs", "uid": "rs-uid",
                                                 "controller": True}]}}
        rs = {"metadata": {"name": "rs", "namespace": "kagent", "uid": "rs-uid",
                           "ownerReferences": [{"kind": "Deployment", "name": name, "uid": "deploy-uid",
                                                "controller": True}]}}
        with patch.object(run.runtime, "command", side_effect=[json.dumps(deploy),
                json.dumps({"items": [pod]}), json.dumps(rs), ""]) as command:
            run.reject_exports(rt)
            self.assertEqual(command.call_args.args[0][-6:],
                             ["pod-1", "-c", "collector", "--", "touch", "/tmp/m15-reject-exports"])
        deploy["metadata"]["uid"] = "replacement"
        with patch.object(run.runtime, "command", return_value=json.dumps(deploy)) as command:
            with self.assertRaises(ValueError):
                run.reject_exports(rt)
            self.assertEqual(command.call_count, 1)


if __name__ == "__main__":
    unittest.main()
