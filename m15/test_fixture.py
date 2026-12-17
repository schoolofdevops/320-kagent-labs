import contextlib
import importlib.util
import io
import json
from pathlib import Path
import threading
import unittest
import urllib.error
import urllib.request

PATH = Path(__file__).resolve().parents[1] / "platform/m15/fixture.py"
fixture = None
if PATH.exists():
    spec = importlib.util.spec_from_file_location("m15_fixture", PATH)
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)


class FixtureTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(fixture, "fixture HTTP server not implemented")
        self.output = io.StringIO()
        self.capture = contextlib.redirect_stdout(self.output)
        self.capture.__enter__()
        self.server = fixture.make_server(("127.0.0.1", 0))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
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
                          "method": method, "params": params or {}}, headers))

    def call(self, args, headers=None):
        return self.rpc("tools/call", {"name": "lookup_release", "arguments": args}, headers)["result"]

    def model(self, mode, stream=False):
        return self.post("/v1/chat/completions", {"model": "synthetic", "stream": stream,
            "messages": [{"role": "user", "content": f"Review release 42 mode={mode}"}],
            "tools": [{"type": "function", "function": {"name": "mcp__lookup_release",
                       "parameters": {"type": "object", "required": ["release", "nonce", "mode"]}}}]})

    def test_model_calls_scoped_tool_with_fresh_nonce(self):
        calls = [json.loads(self.model("slow"))["choices"][0]["message"]["tool_calls"][0]
                 for _ in range(2)]
        args = [json.loads(c["function"]["arguments"]) for c in calls]
        self.assertEqual([(x["release"], x["mode"]) for x in args], [("42", "slow")] * 2)
        self.assertNotEqual(args[0]["nonce"], args[1]["nonce"])
        self.assertNotEqual(calls[0]["id"], calls[1]["id"])
        self.assertIn("[DONE]", self.model("fast", True))

    def test_mcp_receipts_and_typed_results(self):
        with urllib.request.urlopen(self.base + "/ready") as response:
            self.assertEqual(response.status, 200)
        self.assertIn("protocolVersion", self.rpc("initialize")["result"])
        schema = self.rpc("tools/list")["result"]["tools"][0]["inputSchema"]
        self.assertEqual(set(schema["required"]), {"release", "nonce", "mode"})
        trace = "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"
        for i, mode in enumerate(("fast", "slow", "empty", "fail")):
            result = self.call({"release": "42", "nonce": f"{i:032x}", "mode": mode},
                               {"traceparent": trace, "tracestate": "vendor=value"})
            value = json.loads(result["content"][0]["text"])
            self.assertEqual(value["nonce"], f"{i:032x}")
            self.assertEqual(value["status"], "failed" if mode == "fail" else "ok")
            self.assertEqual(value["result_count"], None if mode == "fail" else (0 if mode == "empty" else 1))
            self.assertEqual(result.get("isError", False), mode == "fail")
        receipts = [json.loads(line) for line in self.output.getvalue().splitlines()]
        self.assertEqual(len(receipts), 4)
        for i, receipt in enumerate(receipts):
            self.assertEqual(receipt["nonce"], f"{i:032x}")
            self.assertEqual(receipt["traceparent"], trace)
            self.assertEqual(receipt["tracestate"], "vendor=value")
            self.assertGreaterEqual(receipt["end_monotonic_ns"], receipt["start_monotonic_ns"])
            self.assertEqual(receipt["duration_ns"], receipt["end_monotonic_ns"] - receipt["start_monotonic_ns"])
        self.assertGreaterEqual(receipts[1]["duration_ns"], 650_000_000)
        self.assertEqual(receipts[2]["result_count"], 0)
        self.assertIsNone(receipts[3]["result_count"])

    def test_invalid_or_unauthorized_calls_are_not_success(self):
        for args in ({"release": "43", "nonce": "a" * 32, "mode": "fast"},
                     {"release": "42", "nonce": "bad", "mode": "fast"},
                     {"release": "42", "nonce": "a" * 32, "mode": "unknown"}):
            self.assertTrue(self.call(args)["isError"])
        self.assertEqual(self.output.getvalue(), "")

    def test_model_returns_actual_tool_response_and_handles_missing_tool(self):
        req = {"messages": [{"role": "tool", "content": "actual typed result"}]}
        result = json.loads(self.post("/v1/chat/completions", req))
        self.assertIn("actual typed result", result["choices"][0]["message"]["content"])
        result = json.loads(self.post("/v1/chat/completions", {"messages": []}))
        self.assertNotIn("tool_calls", result["choices"][0]["message"])

    def test_new_user_turn_does_not_reuse_old_tool_result(self):
        tool = {"type": "function", "function": {"name": "team__lookup_release",
                "parameters": {"type": "object", "required": ["release", "nonce", "mode"]}}}
        request = {"model": "synthetic", "tools": [tool], "messages": [
            {"role": "user", "content": "Review release 42 mode=fast"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "old", "type": "function",
                "function": {"name": "team__lookup_release", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "old", "content": "OLD RESULT"},
            {"role": "assistant", "content": "OLD RESULT"},
            {"role": "user", "content": "Review release 42 mode=slow"}]}
        result = json.loads(self.post("/v1/chat/completions", request))
        call = result["choices"][0]["message"]["tool_calls"][0]
        args = json.loads(call["function"]["arguments"])
        self.assertEqual(args["mode"], "slow")
        self.assertEqual(args["release"], "42")
        request["messages"].extend([
            {"role": "assistant", "content": None, "tool_calls": [call]},
            {"role": "tool", "tool_call_id": call["id"], "content": "NEW RESULT"}])
        result = json.loads(self.post("/v1/chat/completions", request))
        self.assertIn("NEW RESULT", result["choices"][0]["message"]["content"])
        self.assertNotIn("OLD RESULT", result["choices"][0]["message"]["content"])

    def test_invalid_modes_do_not_trigger_fast_lookup(self):
        for mode in ("mode=unknown", "mode=slowly", "mode=fast-bad", "mode=", "mode = slow",
                     "mode=fast mode=slow"):
            with self.subTest(mode=mode):
                result = json.loads(self.post("/v1/chat/completions", {
                    "messages": [{"role": "user", "content": "Review release 42 " + mode}],
                    "tools": [{"type": "function", "function": {"name": "lookup_release",
                               "parameters": {"required": ["release", "nonce", "mode"]}}}]}))
                message = result["choices"][0]["message"]
                self.assertNotIn("tool_calls", message)
                self.assertIn("Invalid", message["content"])


if __name__ == "__main__":
    unittest.main()
