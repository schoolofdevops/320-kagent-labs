import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "platform/m20/trace.py"


class TraceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.script = root / "platform/m20/trace.py"
        self.script.parent.mkdir(parents=True)
        if SCRIPT.exists():
            shutil.copy(SCRIPT, self.script)
        (self.script.parent / "verify.py").write_text(
            "import pathlib, sys\n"
            "sys.exit(1 if (pathlib.Path(sys.argv[1]) / 'reject').exists() else 0)\n")
        self.core = root / "core"
        self.managed = self.core / "managed"
        self.managed.mkdir(parents=True)
        self.commit, self.nonce, self.trace = "a" * 40, "b" * 32, "c" * 32
        self.deployment = dict(release="payments-17", commit=self.commit, revision="rev",
                               initial_pin="rev", session_id="session", task_id="task",
                               trace_id=self.trace, agent="agent")
        self.journal = dict(target={"run": "agent"}, objects=[], sessions=[], pending=None)
        call_id = "call_m20_" + self.nonce
        output = dict(release="payments-17", commit=self.commit, nonce=self.nonce,
                      actual=17, decision="approve")
        payload = {"output": json.dumps(output)}
        call = dict(id=call_id, name="lookup_release",
                    args={k: output[k] for k in ("release", "commit", "nonce")})
        response = dict(id=call_id, name="lookup_release", response=payload)
        parts = [dict(data=data, metadata={"kagent.dev/a2a/part-type": kind})
                 for kind, data in (("function_call", call), ("function_response", response))]
        parts.append({"text": "Received lookup record: " + json.dumps(payload)})
        self.task = dict(id="task", contextId="session", status={"state": "TASK_STATE_COMPLETED"},
                         history=[{"role": "ROLE_USER", "contextId": "session",
                                   "taskId": "task",
                                   "parts": [{"text": "Review payments-17 commit " + self.commit}]}],
                         artifacts=[{"parts": parts}])
        self.receipts = [dict(output, traceparent=f"00-{self.trace}-{'d'*16}-01")]
        attrs = {"a2a.task.id": "task", "gen_ai.conversation.id": "session"}
        common = dict(trace_id=self.trace, service="agent", start_time_unix_nano=1,
                      end_time_unix_nano=11, duration_ns=10)
        self.spans = [
            dict(common, name="a2a.request",
                 attributes=dict(attrs, **{"a2a.task.state": "TASK_STATE_COMPLETED"})),
            dict(common, name="execute_tool lookup_release",
                 attributes=dict(attrs, **{"gen_ai.operation.name": "execute_tool",
                                           "gen_ai.tool.name": "lookup_release",
                                           "gen_ai.tool.call.id": call_id}))]
        self.ci = [dict(stage="recovery", commit=self.commit, release="payments-17",
                        expected=17, actual=17, passed=True)]
        self.reviews = [dict(stage="recovery", commit=self.commit, release="payments-17",
                             decision="approve", request_id="e" * 32)]

    def run_trace(self):
        for name, value in (("deployment.json", self.deployment), ("task.json", self.task),
                            ("journal.json", self.journal)):
            (self.managed / name).write_text(json.dumps(value))
        for name, entries in (("collector.log", self.spans), ("fixture.log", self.receipts)):
            (self.managed / name).write_text("\n".join(map(json.dumps, entries)) + "\n")
        for name, data in (("ci.json", self.ci), ("reviews.json", self.reviews)):
            (self.core / name).write_text(json.dumps(data))
        return subprocess.run([sys.executable, "-B", str(self.script), str(self.core)],
                              text=True, capture_output=True)

    def test_valid_evidence(self):
        result = self.run_trace()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_local_verifier_failure_is_fatal(self):
        (self.core / "reject").touch()
        self.assertNotEqual(self.run_trace().returncode, 0)

    def test_invalid_managed_evidence(self):
        mutations = [
            lambda s: s.deployment.update(commit="f" * 40),
            lambda s: s.deployment.update(initial_pin="other"),
            lambda s: s.journal.update(pending={}),
            lambda s: s.journal["target"].update(run="other"),
            lambda s: s.spans.pop(),
            lambda s: s.spans[1]["attributes"].update({"gen_ai.tool.call.id": "wrong"}),
            lambda s: s.spans[0].update(trace_id="f" * 32),
            lambda s: s.spans.append(copy.deepcopy(s.spans[1])),
            lambda s: s.receipts.append(copy.deepcopy(s.receipts[0])),
            lambda s: s.receipts[0].update(nonce="f" * 32),
            lambda s: s.receipts[0].update(commit="f" * 40),
            lambda s: s.receipts[0].update(traceparent="00-" + "f" * 32 + "-" + "d" * 16 + "-01"),
            lambda s: s.task.update(contextId="other"),
            lambda s: s.task["history"][0]["parts"][0].update(text="Review checkout-42 commit " + "f" * 40),
            lambda s: s.task["history"][0]["parts"][0].update(text="Review payments-17 commit " + "f" * 40),
            lambda s: s.task["history"][0].update(role="ROLE_AGENT"),
            lambda s: s.task["history"][0].update(contextId="other"),
            lambda s: s.task["history"][0].update(taskId="other"),
            lambda s: s.task.update(history=[]),
            lambda s: s.task["history"].append(copy.deepcopy(s.task["history"][0])),
            lambda s: s.task["artifacts"][0]["parts"][2].update(text="other"),
        ]
        for mutate in mutations:
            with self.subTest(mutation=mutate):
                self.setUp()
                mutate(self)
                self.assertNotEqual(self.run_trace().returncode, 0)


if __name__ == "__main__":
    unittest.main()
