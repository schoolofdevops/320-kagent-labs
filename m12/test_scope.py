import importlib.util
import json
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from http.server import BaseHTTPRequestHandler

from test_ci import Handler

PLATFORM = pathlib.Path(__file__).resolve().parents[1] / "platform/m12"
sys.path.insert(0, str(PLATFORM))
import ci


class ScopeTest(unittest.TestCase):
    def setUp(self):
        path = PLATFORM / "scope.py"
        self.assertTrue(path.exists(), "scope gate is not implemented")
        spec = importlib.util.spec_from_file_location("scope", path)
        self.scope = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.scope)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.calls, self.server.task, self.server.bad_rpc, self.server.bad_question = [], "task-1", False, False
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.upstream = "http://127.0.0.1:" + str(self.server.server_port)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.receipt = pathlib.Path(self.tmp.name) / "receipt.json"

    def request(self, gate, payload, *, user="ci-user", path="/agents/kagent/reviewer"):
        request = urllib.request.Request(gate.url + path, json.dumps(payload).encode(),
                                         headers={"Content-Type": "application/json", "X-User-Id": user,
                                                  "A2A-Version": "1.0"})
        try:
            with urllib.request.urlopen(request) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code

    def test_client_recovery_and_denials(self):
        with self.scope.gate(self.upstream, "reviewer", "ci-user", "context-1") as gate:
            client = ci.Client("reviewer", "ci-user", "context-1", self.receipt, base_url=gate.url)
            initial = {"jsonrpc": "2.0", "id": "a", "method": "SendMessage",
                       "params": {"message": {"contextId": "context-1", "role": "ROLE_USER", "parts": [{"text": "x"}]}}}
            self.assertEqual(self.request(gate, initial, user="another"), 403)
            self.assertEqual(self.request(gate, initial, path="/agents/kagent/other"), 403)
            wrong_context = json.loads(json.dumps(initial))
            wrong_context["params"]["message"]["contextId"] = "other"
            self.assertEqual(self.request(gate, wrong_context), 403)
            self.assertEqual(len(self.server.calls), 0)
            client.start("Review release")
            wrong_task = {"jsonrpc": "2.0", "id": "a", "method": "GetTask", "params": {"id": "other"}}
            self.assertEqual(self.request(gate, wrong_task), 403)
            wrong_task["method"] = "CancelTask"
            self.assertEqual(self.request(gate, wrong_task), 403)
            wrong_context["params"]["message"]["taskId"] = "task-1"
            self.assertEqual(self.request(gate, wrong_context), 403)
            wrong_context["params"]["message"]["contextId"] = "context-1"
            wrong_context["params"]["message"]["taskId"] = "other"
            self.assertEqual(self.request(gate, wrong_context), 403)
            self.assertEqual(self.request(gate, initial), 403)
            with self.assertRaises(ci.LostReply):
                client.continue_task(simulate_lost_reply=True)
            self.assertTrue(hasattr(gate, "continuations"), "continuation capture not implemented")
            self.assertEqual(gate.continuations, [{
                "task_id": "task-1", "context_id": "context-1",
                "question_id": "question-1", "answers": [{"answer": ["staging"]}],
                "type": "ask_user_response"}])
            script = ("import sys; sys.path.insert(0, sys.argv[1]); from ci import Client; "
                      "print(Client('reviewer','ci-user','context-1',sys.argv[2],base_url=sys.argv[3]).get_task()['status']['state'])")
            result = subprocess.run([sys.executable, "-c", script, str(PLATFORM), str(self.receipt), gate.url],
                                    capture_output=True, text=True, check=True)
            self.assertEqual(result.stdout.strip(), "TASK_STATE_COMPLETED")
            self.assertEqual([x[2]["method"] for x in self.server.calls], ["SendMessage", "SendMessage", "GetTask"])
            self.assertEqual(sum(event["outcome"] == "forwarded" for event in gate.events), 3)
            self.assertEqual(sum(event["outcome"] == "denied" for event in gate.events), 8)
            self.assertNotIn("Review release", json.dumps(gate.events))

    def test_external_upstream_and_redirect_are_rejected(self):
        with self.assertRaises(ValueError):
            with self.scope.gate("http://example.com", "reviewer", "ci-user", "context-1"):
                pass
        with self.assertRaises(ValueError):
            with self.scope.gate(self.upstream + "/other", "reviewer", "ci-user", "context-1"):
                pass

    def test_redirect_is_not_followed_and_failed_initial_is_not_retried(self):
        class Redirect(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.send_response(307)
                self.send_header("Location", self.server.destination)
                self.end_headers()

        redirect = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        redirect.destination = self.upstream + "/agents/kagent/reviewer"
        threading.Thread(target=redirect.serve_forever, daemon=True).start()
        self.addCleanup(redirect.server_close)
        self.addCleanup(redirect.shutdown)
        origin = "http://127.0.0.1:" + str(redirect.server_port)
        request = {"jsonrpc": "2.0", "id": "a", "method": "SendMessage",
                   "params": {"message": {"contextId": "context-1"}}}
        with self.scope.gate(origin, "reviewer", "ci-user", "context-1") as gate:
            self.assertEqual(self.request(gate, request), 502)
            self.assertEqual(self.request(gate, request), 403)
        self.assertEqual(self.server.calls, [])


if __name__ == "__main__":
    unittest.main()
