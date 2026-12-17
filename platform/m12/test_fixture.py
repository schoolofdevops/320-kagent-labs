import unittest
import json
import threading
import urllib.request

try:
    import fixture
except ModuleNotFoundError:
    fixture = None


class FixtureTests(unittest.TestCase):
    def test_streaming_http_tool_call(self):
        self.assertTrue(hasattr(fixture, "make_server"), "HTTP endpoint not implemented")
        server = fixture.make_server(("127.0.0.1", 0))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                data=json.dumps({"model": "synthetic", "messages": [], "stream": True}).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(request) as response:
                data = response.read().decode()
            self.assertIn('"name": "ask_user"', data)
            self.assertIn('"finish_reason": "tool_calls"', data)
            self.assertIn("data: [DONE]", data)
        finally:
            server.shutdown()
            server.server_close()
    def test_initial_request_asks_for_missing_release_environment(self):
        self.assertIsNotNone(fixture, "synthetic model fixture is not implemented")
        reply = fixture.reply({"model": "synthetic", "messages": [
            {"role": "user", "content": "Review release 42"}
        ]})
        choice = reply["choices"][0]
        self.assertEqual(choice["finish_reason"], "tool_calls")
        self.assertEqual(choice["message"]["tool_calls"][0]["function"]["name"], "ask_user")

    def test_tool_answer_produces_final_response(self):
        self.assertIsNotNone(fixture, "synthetic model fixture is not implemented")
        reply = fixture.reply({"model": "synthetic", "messages": [
            {"role": "tool", "content": "staging"}
        ]})
        self.assertEqual(reply["choices"][0]["finish_reason"], "stop")
        self.assertIn("staging", reply["choices"][0]["message"]["content"])


if __name__ == "__main__":
    unittest.main()
