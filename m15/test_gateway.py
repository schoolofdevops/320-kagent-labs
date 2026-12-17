import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import patch

PATH = Path(__file__).resolve().parents[1] / "platform/m15/gateway.py"
spec = importlib.util.spec_from_file_location("m15_gateway", PATH)
gateway = importlib.util.module_from_spec(spec)
if PATH.exists():
    spec.loader.exec_module(gateway)


class GatewayTests(unittest.TestCase):
    def test_measures_client_send_and_retrieval_without_content(self):
        task = {"id": "task-1", "contextId": "session-1",
                "status": {"state": "TASK_STATE_COMPLETED"},
                "artifacts": [{"text": "private-result"}]}

        class FakeRuntime:
            def send(self, sid, prompt, traceparent=None):
                self.args = sid, prompt, traceparent
                return task

        rt = FakeRuntime()
        result, span = gateway.invoke(rt, "session-1", "private-prompt")
        self.assertIs(result, task)
        self.assertEqual(rt.args[:2], ("session-1", "private-prompt"))
        self.assertEqual(rt.args[2], f"00-{span['trace_id']}-{span['span_id']}-01")
        self.assertEqual(span["parent_span_id"], "")
        self.assertEqual(span["service"], "m15-lab-caller")
        self.assertIn("client", span["name"].lower())
        self.assertEqual(span["attributes"]["a2a.task.id"], "task-1")
        self.assertEqual(span["attributes"]["gen_ai.conversation.id"], "session-1")
        self.assertGreater(span["start_time_unix_nano"], 0)
        self.assertGreaterEqual(span["end_time_unix_nano"], span["start_time_unix_nano"])
        self.assertEqual(span["duration_ns"], span["end_time_unix_nano"] - span["start_time_unix_nano"])
        self.assertTrue(span["content_present"])
        self.assertFalse(any(span["content_present"].values()))
        self.assertNotIn("private", json.dumps(span))

    def test_runtime_error_is_sanitized_without_exception_chain(self):
        class FakeRuntime:
            def send(self, *args, **kwargs):
                raise ValueError("private-prompt private-result")

        with self.assertRaises(RuntimeError) as caught:
            gateway.invoke(FakeRuntime(), "session-1", "private-prompt")
        self.assertNotIn("private", str(caught.exception))
        self.assertIsNone(caught.exception.__context__)

    def test_client_span_uses_sdk_and_ignores_global_parent(self):
        from opentelemetry import trace
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.trace import SpanKind

        observed = {}

        class FakeRuntime:
            def send(self, sid, prompt, traceparent=None):
                current = trace.get_current_span()
                observed["kind"] = current.kind
                observed["context"] = current.get_span_context()
                return {"id": "t", "contextId": sid}

        provider = TracerProvider(shutdown_on_exit=False)
        with provider.get_tracer("test").start_as_current_span("unrelated") as parent:
            _, record = gateway.invoke(FakeRuntime(), "s", "p")
            self.assertNotEqual(record["trace_id"], f"{parent.context.trace_id:032x}")
        provider.shutdown()
        self.assertEqual(observed["kind"], SpanKind.CLIENT)
        self.assertEqual(record["span_id"], f"{observed['context'].span_id:016x}")


if __name__ == "__main__":
    unittest.main()
