import importlib.util
import json
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CLIENT = pathlib.Path(__file__).resolve().parents[1] / "platform/m12/ci.py"
URI = "https://kagent.dev/extensions/hitl/v1"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((self.path, {k.lower(): v for k, v in self.headers.items()}, data))
        method = data["method"]
        if method == "SendMessage" and "taskId" not in data["params"]["message"]:
            self.server.state = "TASK_STATE_INPUT_REQUIRED"
        elif method == "SendMessage":
            self.server.state = "TASK_STATE_COMPLETED"
        message = {"extensions": [URI], "metadata": {"other": {"keep": True}, URI: {
            "type": "ask_user_request", "id": "question-1", "questions": [{
                "question": "Which release environment?", "choices": ["staging", "production"],
                "multiple": False}]}}}
        if self.server.bad_question:
            message["metadata"][URI]["questions"][0]["question"] = "Unexpected question?"
        result = {"id": self.server.task, "contextId": "context-1",
                  "status": {"state": self.server.state, "message": message}}
        if method == "SendMessage":
            result = {"task": result}
        if self.server.bad_rpc:
            response_id = "wrong"
        else:
            response_id = data["id"]
        raw = json.dumps({"jsonrpc": "2.0", "id": response_id, "result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class ClientTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue(CLIENT.exists(), "CI client is not implemented")
        spec = importlib.util.spec_from_file_location("ci", CLIENT)
        self.ci = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.ci)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / "receipt.json"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.calls, self.server.task, self.server.bad_rpc, self.server.bad_question = [], "task-1", False, False
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = "http://127.0.0.1:" + str(self.server.server_port)
        self.client = self.ci.Client("reviewer", "ci-user", "context-1", self.path, base_url=self.base)

    def test_send_continue_and_independent_fetch(self):
        self.client.start("Review release")
        receipt = json.loads(self.path.read_text())
        self.assertEqual((receipt["version"], receipt["task_id"], receipt["question_id"]), (1, "task-1", "question-1"))
        self.client.continue_task()
        self.assertEqual(self.client.get_task()["status"]["state"], "TASK_STATE_COMPLETED")
        self.assertEqual([c[2]["method"] for c in self.server.calls], ["SendMessage", "SendMessage", "GetTask"])
        path, headers, send = self.server.calls[1]
        self.assertEqual(path, "/agents/kagent/reviewer")
        self.assertEqual(headers["a2a-version"], "1.0")
        self.assertEqual(headers["x-user-id"], "ci-user")
        self.assertEqual(headers["a2a-extensions"], URI)
        msg = send["params"]["message"]
        self.assertEqual((msg["taskId"], msg["contextId"]), ("task-1", "context-1"))
        self.assertEqual(msg["metadata"][URI], {"type": "ask_user_response", "id": "question-1", "answers": [{"answer": ["staging"]}]})
        self.assertEqual(msg["metadata"]["other"], {"keep": True})

    def test_lost_reply_fresh_process_only_gets(self):
        self.client.start("Review release")
        with self.assertRaises(self.ci.LostReply):
            self.client.continue_task(simulate_lost_reply=True)
        script = ("import sys; sys.path.insert(0, sys.argv[1]); from ci import Client; "
                  "print(Client('reviewer','ci-user','context-1',sys.argv[2],base_url=sys.argv[3]).get_task()['status']['state'])")
        result = subprocess.run([sys.executable, "-c", script, str(CLIENT.parent), str(self.path), self.base],
                                text=True, capture_output=True, check=True)
        self.assertEqual(result.stdout.strip(), "TASK_STATE_COMPLETED")
        with self.assertRaises(ValueError):
            self.client.continue_task()
        self.assertEqual([c[2]["method"] for c in self.server.calls], ["SendMessage", "SendMessage", "GetTask"])

    def test_scope_and_correlation_rejected(self):
        self.client.start("Review release")
        for agent, user, context in [("other", "ci-user", "context-1"), ("reviewer", "other", "context-1"), ("reviewer", "ci-user", "other")]:
            with self.assertRaises(ValueError):
                self.ci.Client(agent, user, context, self.path, base_url=self.base).get_task()
        self.server.task = "other"
        with self.assertRaises(ValueError):
            self.client.get_task()
        self.server.bad_rpc = True
        with self.assertRaises(ValueError):
            self.client.get_task()

    def test_invalid_decisions_are_not_sent(self):
        self.client.start("Review release")
        for decision in [[], ["production"], ["staging", "production"], "staging", [1]]:
            with self.assertRaises(ValueError):
                self.client.continue_task(answer=decision)
        self.assertEqual(len(self.server.calls), 1)

    def test_unexpected_question_and_tampered_question_are_rejected(self):
        self.server.bad_question = True
        with self.assertRaises(ValueError):
            self.client.start("Review release")
        self.assertFalse(self.path.exists())
        self.server.bad_question = False
        self.client.start("Review release")
        data = json.loads(self.path.read_text())
        data["metadata"][URI]["questions"][0]["question"] = "Unexpected question?"
        self.path.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            self.client.continue_task()


if __name__ == "__main__":
    unittest.main()
