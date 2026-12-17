import contextlib
import importlib.util
import io
import json
from pathlib import Path
import re
import threading
import unittest
import urllib.request


PATH = Path(__file__).resolve().parents[1] / "platform/m20/payments.py"
payments = None
if PATH.exists():
    spec = importlib.util.spec_from_file_location("payments", PATH)
    payments = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(payments)

COMMIT = "a" * 40


class PaymentsTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(payments, "payments fixture not implemented")
        namespace = {"__name__": "fixture_test"}
        exec(payments.fixture_source(COMMIT), namespace)
        self.output = io.StringIO()
        self.capture = contextlib.redirect_stdout(self.output)
        self.capture.__enter__()
        self.server = namespace["make_server"](("127.0.0.1", 0))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        if hasattr(self, "server"):
            self.server.shutdown()
            self.server.server_close()
            self.thread.join()
            self.capture.__exit__(None, None, None)

    def post(self, path, data, headers=None):
        req = urllib.request.Request(self.base + path, json.dumps(data).encode(),
                                     {"Content-Type": "application/json", **(headers or {})})
        with urllib.request.urlopen(req) as response:
            return response.read().decode()

    def rpc(self, method, params=None, headers=None):
        return json.loads(self.post("/mcp", {"jsonrpc": "2.0", "id": 1,
                          "method": method, "params": params or {}}, headers))["result"]

    def model(self, messages, stream=False):
        return self.post("/v1/chat/completions", {"messages": messages, "stream": stream,
            "tools": [{"type": "function", "function": {"name": "team__lookup_release"}}]})

    def test_complete_exchange_and_receipt(self):
        with urllib.request.urlopen(self.base + "/ready") as response:
            self.assertEqual(response.status, 200)
        self.assertIn("protocolVersion", self.rpc("initialize"))
        schema = self.rpc("tools/list")["tools"][0]["inputSchema"]
        self.assertEqual(set(schema["required"]), {"release", "commit", "nonce"})
        messages = [{"role": "user", "content": f"Context: staging. Review payments-17 commit {COMMIT}"}]
        choice = json.loads(self.model(messages))["choices"][0]
        call = choice["message"]["tool_calls"][0]
        args = json.loads(call["function"]["arguments"])
        self.assertEqual(args["release"], "payments-17")
        self.assertEqual(args["commit"], COMMIT)
        self.assertRegex(args["nonce"], r"^[0-9a-f]{32}$")
        self.assertEqual(call["id"], "call_m20_" + args["nonce"])
        trace = "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"
        result = self.rpc("tools/call", {"name": "lookup_release", "arguments": args},
                          {"traceparent": trace})
        text = result["content"][0]["text"]
        record = json.loads(text)
        self.assertEqual(record, {**args, "actual": 17, "decision": "approve"})
        self.assertEqual(json.loads(self.output.getvalue()), {**record, "traceparent": trace})
        messages += [{"role": "assistant", "tool_calls": [call]},
                     {"role": "tool", "content": text}]
        final = json.loads(self.model(messages))["choices"][0]["message"]["content"]
        self.assertEqual(final, "Received lookup record: " + text)
        self.assertIn("data: [DONE]", self.model(messages, True))

    def test_rejects_invalid_inputs(self):
        for args in ({"release": "payments-17", "commit": "b" * 40, "nonce": "a" * 32},
                     {"release": "payments-18", "commit": COMMIT, "nonce": "a" * 32},
                     {"release": "payments-17", "commit": COMMIT, "nonce": "bad"}):
            self.assertTrue(self.rpc("tools/call", {"name": "lookup_release",
                                                   "arguments": args})["isError"])
        self.assertEqual(self.output.getvalue(), "")
        for text in (f"Review payments-18 commit {COMMIT}",
                     f"Review payments-17 commit {'b' * 40}",
                     f"Review payments-17 commit {COMMIT}bad"):
            message = json.loads(self.model([{"role": "user", "content": text}]))["choices"][0]["message"]
            self.assertNotIn("tool_calls", message)
            self.assertNotIn("approve", message["content"])

    def test_rejects_invalid_pin(self):
        for pin in ("x" * 40, "A" * 40, "a" * 39, "a" * 41, None):
            with self.assertRaises((ValueError, TypeError)):
                payments.fixture_source(pin)


if __name__ == "__main__":
    unittest.main()
