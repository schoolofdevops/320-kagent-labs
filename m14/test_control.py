import importlib.util
import json
import pathlib
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


PATH = pathlib.Path(__file__).resolve().parents[1] / "platform/m14/control.py"


class Handler(BaseHTTPRequestHandler):
    calls = []
    result = {"structuredContent": {"checkpoint": {"id": "cp"}}}
    mode = "json"

    def log_message(self, *args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append((self.path, dict(self.headers), request))
        if self.mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "/redirected")
            self.end_headers()
            return
        if request["method"] == "initialize":
            result = {"protocolVersion": "2025-03-26", "capabilities": {}}
        else:
            result = self.result
        body = json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}).encode()
        if self.mode == "sse":
            body = b"event: message\ndata: " + body + b"\n\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if self.mode == "sse" else "application/json")
        self.send_header("Mcp-Session-Id", "fake-session")
        self.end_headers()
        self.wfile.write(body)


class ControlTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join()
        cls.server.server_close()

    def setUp(self):
        Handler.calls = []
        Handler.mode = "json"
        Handler.result = {"structuredContent": {"checkpoint": {"id": "cp"}}}

    def client(self):
        spec = importlib.util.spec_from_file_location("control", PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.Client(self.server.server_port, "learner")

    def test_create_checkpoint_sends_expected_arguments_and_returns_object(self):
        client = self.client()
        self.assertEqual(client.create_checkpoint("s", "t", "r"), {"id": "cp"})
        self.assertEqual(Handler.calls[-1][2]["params"], {
            "name": "create_session_checkpoint",
            "arguments": {"session_id": "s", "expected_head_task_id": "t", "request_id": "r"},
        })

    def test_methods_and_identity(self):
        client = self.client()
        cases = [
            ("get_checkpoint", ("cp",), "get_session_checkpoint", {"checkpoint_id": "cp"}, {"checkpoint": {"id": "cp"}}, {"id": "cp"}),
            ("list_checkpoints", ("s",), "list_session_checkpoints", {"session_id": "s"}, {"checkpoints": [{"id": "cp"}]}, [{"id": "cp"}]),
            ("fork", ("cp", "r"), "fork_session", {"checkpoint_id": "cp", "request_id": "r"}, {"session": {"id": "s"}}, {"id": "s"}),
            ("delete_checkpoint", ("cp",), "delete_session_checkpoint", {"checkpoint_id": "cp"}, {"checkpoint_id": "cp"}, {"checkpoint_id": "cp"}),
            ("delete_session", ("s",), "delete_session", {"session_id": "s"}, {"session": {"id": "s"}}, {"id": "s"}),
        ]
        for method, args, name, arguments, payload, expected in cases:
            with self.subTest(method=method):
                Handler.result = {"structuredContent": payload}
                self.assertEqual(getattr(client, method)(*args), expected)
                path, headers, request = Handler.calls[-1]
                self.assertEqual(path, "/mcp")
                self.assertEqual(headers["X-User-Id"], "learner")
                self.assertEqual(headers["Mcp-Session-Id"], "fake-session")
                self.assertEqual(request["params"], {"name": name, "arguments": arguments})

    def test_sse_and_text_json_result(self):
        Handler.mode = "sse"
        Handler.result = {"content": [{"type": "text", "text": json.dumps({"checkpoint": {"id": "cp"}})}]}
        self.assertEqual(self.client().get_checkpoint("cp"), {"id": "cp"})

    def test_tool_error_is_not_retried(self):
        client = self.client()
        Handler.result = {"isError": True, "content": [{"type": "text", "text": "denied"}],
                          "structuredContent": {"checkpoint": {"id": "bad"}}}
        with self.assertRaises(Exception):
            client.create_checkpoint("s", "t", "r")
        self.assertEqual(len(Handler.calls), 2)

    def test_redirect_is_not_followed(self):
        Handler.mode = "redirect"
        with self.assertRaises(Exception):
            self.client()
        self.assertEqual(len(Handler.calls), 1)

    def test_pagination_is_not_silently_discarded(self):
        client = self.client()
        Handler.result = {"structuredContent": {"checkpoints": [], "next_page_token": "next"}}
        with self.assertRaises(Exception):
            client.list_checkpoints("s")

    def test_unstructured_or_missing_result_is_rejected(self):
        client = self.client()
        for result in ({}, {"content": [{"type": "text", "text": "not JSON"}]},
                       {"structuredContent": {"checkpoint": None}}):
            with self.subTest(result=result):
                Handler.result = result
                with self.assertRaises(Exception):
                    client.get_checkpoint("cp")

    def test_session_deletion_rejects_mismatched_identity(self):
        client = self.client()
        Handler.result = {"structuredContent": {"session": {"id": "other"}}}
        with self.assertRaises(Exception):
            client.delete_session("s")

    def test_tool_error_preserves_structured_reason(self):
        client = self.client()
        Handler.result = {"isError": True, "_meta": {"kagent.dev/error-reason": "KAGENT_CHECKPOINT_SNAPSHOT_PENDING"}}
        try:
            client.create_checkpoint("s", "t", "r")
        except Exception as exc:
            self.assertEqual(exc.reason, "KAGENT_CHECKPOINT_SNAPSHOT_PENDING")
        else:
            self.fail("expected error")

    def test_tool_error_exposes_text_when_structured_reason_absent(self):
        client = self.client()
        Handler.result = {"isError": True, "content": [
            {"type": "text", "text": "rpc error: code = FailedPrecondition desc = task requires input"}]}
        with self.assertRaises(Exception) as caught:
            client.get_checkpoint("cp")
        self.assertEqual(caught.exception.reason,
                         "rpc error: code = FailedPrecondition desc = task requires input")


if __name__ == "__main__":
    unittest.main()
