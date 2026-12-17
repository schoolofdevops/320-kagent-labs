"""Offline tests for the M20 managed capture."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "platform/m20/managed.py"


class ManagedTests(unittest.TestCase):
    def test_managed_stage_exists(self):
        self.assertTrue(SCRIPT.is_file(), "managed capture CLI is missing")

    def test_factory_override_restores_and_binds_commit(self):
        if not SCRIPT.exists():
            self.skipTest("managed stage missing")
        spec = importlib.util.spec_from_file_location("managed_m20", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        original = mod.resources.resources
        commit = "a" * 40
        with mock.patch.dict(sys.modules, {"payments": mock.Mock(fixture_source=lambda c: "fixture:" + c)}):
            with self.assertRaisesRegex(RuntimeError, "stop"):
                with mod.payment_resources(commit):
                    objects = mod.resources.resources("m15-" + "1" * 16)
                    fixture = next(o for o in objects if o["kind"] == "ConfigMap")
                    agent = next(o for o in objects if o["kind"] == "Agent")
                    self.assertEqual(fixture["data"]["fixture.py"], "fixture:" + commit)
                    prompt = agent["spec"]["template"]["inline"]["systemPrompt"]
                    self.assertIn(commit, prompt)
                    self.assertIn("payments-17", prompt)
                    raise RuntimeError("stop")
        self.assertIs(mod.resources.resources, original)

    def test_matching_spans_require_both_task_and_trace(self):
        if not SCRIPT.exists():
            self.skipTest("managed stage missing")
        spec = importlib.util.spec_from_file_location("managed_m20", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        def span(name, task, trace):
            return json.dumps({"name": name, "trace_id": trace,
                               "attributes": {"a2a.task.id": task}})
        log = "\n".join((span("a2a.request", "task", "trace"),
                         span("execute_tool lookup_release", "other", "trace")))
        self.assertFalse(mod.has_export(log, "task", "trace"))
        log += "\n" + span("execute_tool lookup_release", "task", "trace")
        self.assertTrue(mod.has_export(log, "task", "trace"))

    def test_capture_binds_revision_trace_and_task(self):
        spec = importlib.util.spec_from_file_location("managed_m20", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        rt = mock.Mock()
        rt.agent = "m15-" + "1" * 16
        rt.create_session.return_value = "session"
        rt.send.return_value = {"id": "task", "contextId": "session",
                                "status": {"state": "TASK_STATE_COMPLETED"}}
        rt.logs.return_value = "fixture receipt\n"
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            with mock.patch.object(mod, "prepared_revision", return_value="revision"), \
                    mock.patch.object(mod, "session_pin", return_value="revision"), \
                    mock.patch.object(mod, "wait_export", return_value="collector\n"):
                mod.capture(rt, out, "a" * 40)
                with self.assertRaises(FileExistsError):
                    mod.capture(rt, out, "a" * 40)
                self.assertEqual(rt.send.call_count, 1)
            saved = json.loads((out / "deployment.json").read_text())
            self.assertEqual(saved["initial_pin"], "revision")
            self.assertEqual(saved["commit"], "a" * 40)
            self.assertRegex(saved["trace_id"], r"^[0-9a-f]{32}$")
            args, kwargs = rt.send.call_args
            self.assertEqual(args, ("session", "Review payments-17 commit " + "a" * 40))
            self.assertRegex(kwargs["traceparent"], "^00-" + saved["trace_id"] + r"-[0-9a-f]{16}-01$")
            self.assertEqual((out / "fixture.log").read_text(), "fixture receipt\n")
            self.assertEqual((out / "collector.log").read_text(), "collector\n")
            self.assertEqual(json.loads((out / "task.json").read_text())["id"], "task")


if __name__ == "__main__":
    unittest.main()
