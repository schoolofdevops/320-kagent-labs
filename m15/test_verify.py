import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "platform/m15/verify.py"


class VerifyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.capture = {"agent": "agent", "optional": False, "modes": []}
        self.files, self.receipts, self.spans = {}, [], []
        self.journal = {"target": {"run": "agent"}, "objects": [], "sessions": [], "pending": None}
        self.fixture_tail = ""
        for index, mode in enumerate(("fast", "slow", "empty"), 1):
            nonce, trace, sid, taskid = f"{index:032x}", f"{index+10:032x}", f"session-{index}", f"task-{index}"
            callid = "call_m15_" + nonce
            count = 0 if mode == "empty" else 1
            result = {"release": "42", "nonce": nonce, "mode": mode, "status": "ok", "result_count": count}
            call = {"id": callid, "name": "lookup_release", "args": {"release": "42", "nonce": nonce, "mode": mode}}
            response = {"id": callid, "name": "lookup_release", "response": {"output": json.dumps(result)}}
            parts = [{"data": value, "metadata": {"kagent.dev/a2a/part-type": kind}}
                     for value, kind in ((response, "function_response"), (call, "function_call"))]
            task = {"id": taskid, "contextId": sid, "status": {"state": "TASK_STATE_COMPLETED"},
                    "artifacts": [{"parts": parts}]}
            duration = 700000000 if mode == "slow" else 10000000
            attrs = {"a2a.task.id": taskid, "gen_ai.conversation.id": sid}
            caller = {"trace_id": trace, "span_id": f"{index+20:016x}", "name": "m15 client send and retrieve",
                      "service": "m15-lab-caller", "attributes": attrs, "start_time_unix_nano": 1,
                      "end_time_unix_nano": 1000000001, "duration_ns": 1000000000}
            self.files[mode] = (task, caller)
            self.capture["modes"].append({"mode": mode, "session_id": sid, "task_id": taskid, "trace_id": trace})
            self.receipts.append({**result, "start_monotonic_ns": 10, "end_monotonic_ns": 10 + duration,
                                  "duration_ns": duration, "traceparent": f"00-{trace}-{'f'*16}-01"})
            request = {"trace_id": trace, "name": "a2a.request", "service": "agent",
                       "attributes": {**attrs, "a2a.task.state": "TASK_STATE_COMPLETED"},
                       "start_time_unix_nano": 1, "end_time_unix_nano": duration+1, "duration_ns": duration}
            tool = {"trace_id": trace, "name": "execute_tool lookup_release", "service": "agent",
                    "attributes": {**attrs, "gen_ai.operation.name": "execute_tool",
                                   "gen_ai.tool.name": "lookup_release", "gen_ai.tool.call.id": callid},
                    "content_present": {"gen_ai.tool.call.result": False, "gcp.vertex.agent.tool_response": True},
                    "start_time_unix_nano": 1, "end_time_unix_nano": duration+1, "duration_ns": duration}
            self.spans.extend([request, tool])

    def verify(self):
        (self.path / "capture.json").write_text(json.dumps(self.capture))
        (self.path / "journal.json").write_text(json.dumps(self.journal))
        for mode, (task, caller) in self.files.items():
            (self.path / f"{mode}-task.json").write_text(json.dumps(task))
            (self.path / f"{mode}-caller.json").write_text(json.dumps(caller))
        for name, entries in (("fixture.log", self.receipts), ("collector.log", self.spans)):
            (self.path / name).write_text("\n".join(map(json.dumps, entries))
                                          + (self.fixture_tail if name == "fixture.log" else ""))
        return subprocess.run([sys.executable, str(SCRIPT), str(self.path)], capture_output=True, text=True)

    def test_valid_core(self):
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stderr)
        for word in ("fast", "slow", "empty", "legacy", "standard"):
            self.assertIn(word, result.stdout.lower())

    def test_corruptions_fail(self):
        mutations = [
            lambda: self.receipts[0].__setitem__("nonce", self.receipts[1]["nonce"]),
            lambda: self.receipts[0].__setitem__("traceparent", self.receipts[1]["traceparent"]),
            lambda: self.receipts[0].__setitem__("result_count", 0),
            lambda: self.receipts.append(copy.deepcopy(self.receipts[0])),
            lambda: self.spans.pop(1),
            lambda: self.spans[1].__setitem__("duration_ns", 1),
            lambda: self.spans[3].update({"end_time_unix_nano": 2, "duration_ns": 1}),
            lambda: self.spans.append(copy.deepcopy(self.spans[1])),
            lambda: self.files["fast"][0]["artifacts"][0]["parts"][0]["data"]["response"].__setitem__("output", "{}"),
            lambda: self.journal.__setitem__("pending", {}),
            lambda: self.capture["modes"].append(self.capture["modes"][0]),
            lambda: self.journal.pop("target"),
            lambda: self.journal["target"].__setitem__("run", "other"),
            lambda: self.receipts.append({"nonce": "f" * 32}),
            lambda: setattr(self, "fixture_tail", "\n{broken"),
            lambda: self.spans[1]["content_present"].__setitem__("gen_ai.tool.call.result", True),
            lambda: self.spans[1]["content_present"].__setitem__("gcp.vertex.agent.tool_response", False),
            lambda: self.spans[3].update({"end_time_unix_nano": 680000001, "duration_ns": 680000000}),
        ]
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                self.setUp()
                mutation()
                self.assertNotEqual(self.verify().returncode, 0)

    def test_optional_failure_and_export_rejection(self):
        self.capture["optional"] = True
        self.receipts = self.receipts[:2]
        self.capture["modes"] = [entry for entry in self.capture["modes"] if entry["mode"] != "empty"]
        self.capture["modes"][0]["mode"] = "fail"
        task, caller = self.files.pop("fast")
        call = task["artifacts"][0]["parts"][1]["data"]
        call["args"]["mode"] = "fail"
        result = {"mode": "fail", "nonce": call["args"]["nonce"], "release": "42", "status": "failed", "result_count": None}
        task["artifacts"][0]["parts"][0]["data"]["response"] = {
            "error": "Tool execution failed. Details: " + json.dumps(result), "isError": True}
        self.files["fail"] = (task, caller)
        self.receipts[0].update(result)
        slow = self.capture["modes"][1]
        rejected_span = {"trace_id": slow["trace_id"], "task_id": slow["task_id"],
                         "span_id": "1234567890abcdef", "name": "execute_tool lookup_release",
                         "call_id": self.files["slow"][0]["artifacts"][0]["parts"][1]["data"]["id"]}
        self.spans = self.spans[:2] + [{"event": "export_rejected", "http_status": 503,
                                      "spans": [rejected_span]}]
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stderr)
        del self.receipts[0]["result_count"]
        self.assertNotEqual(self.verify().returncode, 0)
        self.receipts[0]["result_count"] = None
        self.assertEqual(self.verify().returncode, 0)
        self.assertIn("delay_window", result.stdout)
        self.spans[1]["content_present"]["gen_ai.tool.call.result"] = True
        self.assertNotEqual(self.verify().returncode, 0)
        self.spans[1]["content_present"]["gen_ai.tool.call.result"] = False
        normal_tool = self.spans.pop(1)
        self.assertNotEqual(self.verify().returncode, 0)
        self.spans.insert(1, normal_tool)
        self.spans.append(copy.deepcopy(self.spans[-1]))
        self.assertEqual(self.verify().returncode, 0)
        self.spans.pop()
        self.spans[-1]["spans"] = [dict(rejected_span, task_id="other"),
                                    dict(rejected_span, trace_id="f" * 32)]
        self.assertNotEqual(self.verify().returncode, 0)
        self.spans[-1]["spans"] = [rejected_span]
        del self.files["fail"][0]["artifacts"][0]["parts"][0]["data"]["response"]["isError"]
        self.assertNotEqual(self.verify().returncode, 0)
        self.files["fail"][0]["artifacts"][0]["parts"][0]["data"]["response"]["isError"] = True
        self.spans[-1]["http_status"] = 200
        self.assertNotEqual(self.verify().returncode, 0)

    def test_captured_probe_task_and_span_shapes(self):
        probe = Path("/private/var/folders/zs/4h4fws5550b1yj9tzx0cp6zr0000gn/T/opencode/"
                     "320-isolated.16KFK1UG/m15-probe-snapshot.k4NOb8Zh/evidence")
        if not (probe / "probe-results.json").exists():
            self.skipTest("private probe capture unavailable")
        data = json.loads((probe / "probe-results.json").read_text())
        journal = json.loads((probe / "journal.json").read_text())
        self.capture = {"agent": journal["target"]["run"], "optional": False, "modes": []}
        self.journal = journal
        self.receipts = [item for line in (probe / "fixture.log").read_text().splitlines()
                         if (item := json.loads(line))["mode"] != "fail"]
        self.spans = [json.loads(line) for line in (probe / "collector.log").read_text().splitlines()]
        self.files = {}
        for mode in ("fast", "slow", "empty"):
            item = data["modes"][mode]
            task = item["task"]
            sid, trace = item["session_id"], item["trace_id"]
            self.capture["modes"].append({"mode": mode, "session_id": sid,
                                          "task_id": task["id"], "trace_id": trace})
            # The probe predates gateway.py; this caller envelope is synthetic.
            caller = {"trace_id": trace, "span_id": item["parent_span_id"],
                      "name": "m15 client send and retrieve", "service": "m15-lab-caller",
                      "attributes": {"a2a.task.id": task["id"], "gen_ai.conversation.id": sid},
                      "start_time_unix_nano": 1, "end_time_unix_nano": 2, "duration_ns": 1}
            self.files[mode] = (task, caller)
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
