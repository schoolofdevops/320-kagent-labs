import importlib.util
import json
from pathlib import Path
import threading
import unittest
import urllib.error
import urllib.request

PATH = Path(__file__).resolve().parents[2] / "platform/m13/managed/fixture.py"
if PATH.exists():
    spec = importlib.util.spec_from_file_location("m13_fixture", PATH)
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
else:
    fixture = None


class FixtureTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(fixture, "fixture HTTP server not implemented")
        self.server = fixture.make_server(("127.0.0.1", 0))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def post(self, path, data, headers=None):
        req = urllib.request.Request(self.base + path, json.dumps(data).encode(),
                                     {"Content-Type": "application/json", **(headers or {})})
        with urllib.request.urlopen(req) as res:
            return res.read().decode()

    def rpc(self, method, params=None, principal=None):
        return json.loads(self.post("/mcp", {"jsonrpc": "2.0", "id": 1,
            "method": method, "params": params or {}},
            {"X-Review-Principal": principal} if principal else {}))

    def test_ready_and_mcp(self):
        with urllib.request.urlopen(self.base + "/ready") as res:
            self.assertEqual(res.status, 200)
        self.assertIn("protocolVersion", self.rpc("initialize", {"protocolVersion": "2025-03-26"})["result"])
        self.assertEqual(self.rpc("tools/list")["result"]["tools"][0]["name"], "lookup_release")
        results = []
        for principal in ("parent", "remote"):
            result = self.rpc("tools/call", {"name": "lookup_release",
                "arguments": {"release": "42", "nonce": "a" * 32}}, principal)["result"]
            results.append(result["content"][0]["text"])
            self.assertIn(principal, results[-1])
        self.assertNotEqual(*results)
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.rpc("tools/call", {"name": "lookup_release", "arguments": {"release": "42"}}, "wrong")
        self.assertEqual(error.exception.code, 403)

    def test_same_release_has_distinct_synthetic_grants(self):
        params = {"name": "lookup_release", "arguments": {"release": "42", "nonce": "a" * 32}}
        parent = self.rpc("tools/call", params, "parent")["result"]
        remote = self.rpc("tools/call", params, "remote")["result"]
        self.assertTrue(parent.get("isError"), "parent grant must deny the same lookup")
        self.assertFalse(remote.get("isError", False))
        self.assertEqual(json.loads(remote["content"][0]["text"])["release"], "42")

    def test_model_offered_names_and_tool_results(self):
        tool = {"type": "function", "function": {"name": "team__reviewer",
                "parameters": {"type": "object", "properties": {"task": {"type": "string"}},
                               "required": ["task"]}}}
        request = {"model": "fixture", "messages": [], "tools": [tool]}
        result = json.loads(self.post("/v1/chat/completions", request))
        self.assertIn("tool_calls", result["choices"][0]["message"])
        call = result["choices"][0]["message"]["tool_calls"][0]["function"]
        self.assertEqual(call["name"], "team__reviewer")
        self.assertIn("42", json.loads(call["arguments"])["task"])
        request["tools"][0]["function"]["name"] = "team__lookup_release"
        request["tools"][0]["function"]["parameters"]["required"] = ["release"]
        request["stream"] = True
        stream = self.post("/v1/chat/completions", request)
        self.assertIn("team__lookup_release", stream)
        self.assertIn("[DONE]", stream)
        request["stream"] = False
        request["messages"] = [{"role": "tool", "content": "actual record"}]
        result = json.loads(self.post("/v1/chat/completions", request))
        self.assertIn("actual record", result["choices"][0]["message"]["content"])

    def test_adk_transfer_to_shared_reviewer(self):
        result = fixture.reply({"model": "fixture", "messages": [], "tools": [{
            "type": "function", "function": {"name": "transfer_to_agent",
            "parameters": {"type": "object", "required": ["agent_name"]}}}]})
        self.assertIn("tool_calls", result["choices"][0]["message"])
        call = result["choices"][0]["message"]["tool_calls"][0]["function"]
        self.assertEqual(call["name"], "transfer_to_agent")
        self.assertEqual(json.loads(call["arguments"]), {"agent_name": "reviewer"})

    def test_child_prefers_lookup_over_transfer(self):
        tools = [{"type": "function", "function": {"name": name, "parameters": {
            "required": required}}} for name, required in [
                ("transfer_to_agent", ["agent_name"]), ("lookup_release", ["release"])]]
        result = fixture.reply({"messages": [], "tools": tools})
        call = result["choices"][0]["message"]["tool_calls"][0]["function"]
        self.assertEqual(call["name"], "lookup_release")

    def test_lookup_nonce_is_fresh_and_echoed_by_server(self):
        tool = {"type": "function", "function": {"name": "lookup_release",
                "parameters": {"required": ["release", "nonce"]}}}
        calls = [fixture.reply({"messages": [], "tools": [tool]})["choices"][0]
                 ["message"]["tool_calls"][0] for _ in range(2)]
        args = [json.loads(call["function"]["arguments"]) for call in calls]
        self.assertNotEqual(args[0]["nonce"], args[1]["nonce"])
        self.assertNotEqual(calls[0]["id"], calls[1]["id"])
        schema = self.rpc("tools/list")["result"]["tools"][0]["inputSchema"]
        self.assertIn("nonce", schema["required"])
        result = self.rpc("tools/call", {"name": "lookup_release",
                          "arguments": args[0]}, "remote")["result"]
        self.assertEqual(json.loads(result["content"][0]["text"])["nonce"], args[0]["nonce"])


if __name__ == "__main__":
    unittest.main()
