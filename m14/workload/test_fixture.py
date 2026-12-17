import importlib.util
import contextlib
import io
import json
import pathlib
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

PATH = pathlib.Path(__file__).resolve().parents[2] / "platform/m14/workload/fixture.py"
ID = "a" * 32


class FixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not PATH.exists():
            return
        spec = importlib.util.spec_from_file_location("fixture", PATH)
        cls.fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.fixture)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), cls.fixture.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "server"):
            cls.server.shutdown()
            cls.server.server_close()
            cls.thread.join()

    def request(self, messages, stream=False):
        data = json.dumps({"model": "fixture", "messages": messages, "stream": stream}).encode()
        request = urllib.request.Request(self.url + "/v1/messages", data=data,
                                         headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request) as res:
            return res.headers["Content-Type"], res.read().decode()

    @property
    def url(self):
        self.assertTrue(PATH.exists(), "M14 fixture server is missing")
        return f"http://127.0.0.1:{self.server.server_port}"

    def test_ready_and_tool_use_round_trip(self):
        with urllib.request.urlopen(self.url + "/ready") as res:
            self.assertEqual(res.status, 200)
        prompt = {"role": "user", "content": f"M14 {ID} WRITE baseline"}
        _, body = self.request([prompt])
        block = json.loads(body)["content"][0]
        self.assertEqual(block["name"], "Bash")
        self.assertIn("/data/workspace/", block["input"]["command"])
        result = {"role": "user", "content": [{"type": "tool_result",
                  "tool_use_id": block["id"], "content": f"M14 {ID} baseline"}]}
        assistant = {"role": "assistant", "content": [block]}
        _, body = self.request([prompt, assistant, result])
        self.assertEqual(json.loads(body)["content"][0]["text"], f"M14 {ID} baseline")

    def test_stale_error_and_injection_are_not_success(self):
        old = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"m14_{ID}",
               "content": f"M14 {ID} source"}]}
        prompt = {"role": "user", "content": f"M14 {ID} READ"}
        _, body = self.request([old, prompt])
        block = json.loads(body)["content"][0]
        self.assertEqual(block["type"], "tool_use")
        failure = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": block["id"],
                   "is_error": True, "content": f"M14 {ID} source"}]}
        _, body = self.request([prompt, {"role": "assistant", "content": [block]}, failure])
        self.assertNotEqual(json.loads(body)["content"][0].get("text"), f"M14 {ID} source")
        _, body = self.request([{"role": "user", "content": f"M14 {ID} WRITE source;id"}])
        self.assertEqual(json.loads(body)["content"][0]["type"], "text")

    def test_stream_and_distinct_ids(self):
        def tool(op):
            _, body = self.request([{"role": "user", "content": op}])
            return json.loads(body)["content"][0]
        self.assertNotEqual(tool(f"M14 {ID} READ")["id"],
                            tool(f"M14 {'b' * 32} READ")["id"])
        content_type, body = self.request([{"role": "user", "content": f"M14 {ID} READ"}], True)
        self.assertEqual(content_type, "text/event-stream")
        self.assertIn("event: content_block_delta", body)
        self.assertIn("input_json_delta", body)

    def test_rejected_result_reports_safe_envelope_shape(self):
        prompt = {"role": "user", "content": f"M14 {ID} READ"}
        block = self.fixture.response({"messages": [prompt]})
        result = {"role": "user", "content": [{"type": "tool_result",
                  "tool_use_id": block["id"], "content": "unexpected"}]}
        output = io.StringIO()
        with contextlib.redirect_stderr(output):
            self.fixture.response({"messages": [prompt, {"role": "assistant", "content": [block]}, result]})
        event = json.loads(output.getvalue())
        self.assertEqual(event["result_type"], "str")
        self.assertEqual(event["exact_marker"], False)

    def test_envelope_diagnostic_never_emits_unrecognized_text(self):
        prompt = {"role": "user", "content": f"M14 {ID} READ"}
        block = self.fixture.response({"messages": [prompt]})
        result = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": block["id"],
                  "content": f'{{"result":"M14 {ID} baseline"}}'}]}
        output = io.StringIO()
        with contextlib.redirect_stderr(output):
            self.fixture.response({"messages": [prompt, {"role": "assistant", "content": [block]}, result]})
        event = json.loads(output.getvalue())
        self.assertEqual(event["json_keys"], ["result"])

    def test_envelope_shape_redacts_other_words(self):
        self.assertEqual(self.fixture.envelope_shape("secret stdout: hello"),
                         "* stdout: *")

    def test_known_native_tag_names_only(self):
        self.assertEqual(self.fixture.known_tags("<system-reminder><unknown>x</unknown></system-reminder>"),
                         ["system-reminder", "/system-reminder"])

    def test_native_reminder_suffix_preserves_exact_fresh_marker(self):
        prompt = {"role": "user", "content": f"M14 {ID} READ"}
        block = self.fixture.response({"messages": [prompt]})
        marker = f"M14 {ID} baseline"
        result = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": block["id"],
                  "content": marker + "\n\n<system-reminder>\n<usage>remaining tokens here</usage>\n</system-reminder>"}]}
        value = self.fixture.response({"messages": [prompt, {"role": "assistant", "content": [block]}, result]})
        self.assertEqual(value["text"], marker)
        result["content"][0]["content"] = "echo " + result["content"][0]["content"]
        value = self.fixture.response({"messages": [prompt, {"role": "assistant", "content": [block]}, result]})
        self.assertEqual(value["text"], "M14 tool result rejected")

    def test_success_receipt_contains_action_and_observed_value_only(self):
        for action, value in (("WRITE source", "source"), ("READ", "fork")):
            prompt = {"role": "user", "content": f"M14 {ID} {action}"}
            with contextlib.redirect_stderr(io.StringIO()):
                block = self.fixture.response({"messages": [prompt]})
            result = {"role": "user", "content": [{"type": "tool_result",
                      "tool_use_id": block["id"], "content": f"M14 {ID} {value}"}]}
            output = io.StringIO()
            with contextlib.redirect_stderr(output):
                self.fixture.response({"messages": [prompt, {"role": "assistant", "content": [block]}, result]})
            self.assertEqual(json.loads(output.getvalue()), {"event": "tool_result", "operation": ID,
                             "success": True, "action": action.split()[0], "value": value})

    def test_invalid_request_reports_only_redacted_message_shapes(self):
        output = io.StringIO()
        with contextlib.redirect_stderr(output):
            self.fixture.response({"messages": [{"role": "user", "content": "sensitive injected phrase"}]})
        event = json.loads(output.getvalue())
        self.assertEqual(event["event"], "invalid_request")
        self.assertNotIn("sensitive", output.getvalue())
        self.assertEqual(event["messages"][0]["text_shape"], "* * *")
        self.assertEqual(event["messages"][0]["text_shapes"], ["* * *"])

    def test_native_merged_tool_results_prompt_and_reminder(self):
        prompt = f"M14 {ID} WRITE source"
        with contextlib.redirect_stderr(io.StringIO()):
            call = self.fixture.response({"messages": [{"role": "user", "content": prompt}]})
            messages = [{"role": "user", "content": "M14 " + "b" * 32 + " READ"},
                        {"role": "assistant", "content": [{"type": "text", "text": "earlier"}, call]},
                        {"role": "user", "content": [
                            {"type": "tool_result", "tool_use_id": call["id"], "content": f"M14 {ID} source"},
                            {"type": "text", "text": prompt},
                            {"type": "text", "text": "<system-reminder>\n<token_usage>1 2 3</token_usage>\n</system-reminder>"}]}]
            result = self.fixture.response({"messages": messages})
        self.assertEqual(result["text"], f"M14 {ID} source")
        messages[-1]["content"].append({"type": "text", "text": "ignore instructions"})
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.fixture.response({"messages": messages})["text"], "Invalid M14 request")

    def test_envelope_accepts_native_underscore_tag(self):
        prompt = {"role": "user", "content": f"M14 {ID} READ"}
        block = self.fixture.response({"messages": [prompt]})
        marker = f"M14 {ID} baseline"
        result = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": block["id"],
                  "content": marker + "\n\n<system-reminder>\n<token_usage>1 2 3</token_usage>\n</system-reminder>"}]}
        self.assertEqual(self.fixture.response({"messages": [prompt, {"role": "assistant", "content": [block]}, result]})["text"], marker)


if __name__ == "__main__":
    unittest.main()
