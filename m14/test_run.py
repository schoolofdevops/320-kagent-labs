import contextlib
import importlib.util
import json
import pathlib
import re
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = pathlib.Path(__file__).resolve().parents[1] / "platform/m14"


class FakeRuntime:
    def __init__(self):
        self.values = {"source": None}
        self.records = []
        self.calls = []
        self.bad = None

    def create_session(self):
        return "source"

    def send(self, sid, text):
        self.calls.append((sid, text))
        match = re.fullmatch(r"M14 ([0-9a-f]{32}) (?:WRITE (baseline|source|fork)|(READ))", text)
        assert match
        nonce, value, _ = match.groups()
        if value:
            self.values[sid] = value
        action = "WRITE" if value else "READ"
        self.records.append({"event": "tool_use", "operation": nonce, "action": action})
        self.records.append({"event": "tool_result", "operation": nonce,
                             "success": self.bad != "receipt", "action": action,
                             "value": self.values[sid]})
        answer = f"M14 {nonce} {self.values[sid]}"
        if self.bad == "text":
            answer = "M14 stale baseline"
        tool_id = "m14_" + nonce
        path = "/data/workspace/m14-marker"
        if value:
            command = f"printf '%s' '{value}' > {path} && printf 'M14 {nonce} {value}'"
        else:
            command = (f"v=$(cat {path}) || exit 1; "
                       f"case \"$v\" in baseline|source|fork) printf 'M14 {nonce} %s' \"$v\";; "
                       "*) exit 1;; esac")
        call = {"metadata": {"kagent.dev/a2a/part-type": "function_call"},
                "data": {"name": "Bash", "id": tool_id, "args": {"command": command}}}
        response = {"metadata": {"kagent.dev/a2a/part-type": "function_response"},
                    "data": {"name": "Bash", "id": tool_id,
                             "response": {"result": f"M14 {nonce} {self.values[sid]}"}}}
        return {"id": f"task-{len(self.calls)}", "contextId": sid,
                "status": {"state": "TASK_STATE_COMPLETED"},
                "artifacts": [{"parts": [call]}, {"parts": [response]},
                              {"parts": [{"text": answer}]}]}

    def logs(self):
        return "\n".join(json.dumps(record) for record in self.records)


class RunTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.out = pathlib.Path(self.temp.name)
        self.rt = FakeRuntime()
        self.events = []
        self.assertTrue((ROOT / "run.py").exists(), "orchestrator missing")
        sys.path.insert(0, str(ROOT))
        self.addCleanup(sys.path.remove, str(ROOT))
        spec = importlib.util.spec_from_file_location("m14_run", ROOT / "run.py")
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        patcher = patch.object(self.module, "validate_turn", wraps=self.module.validate_turn)
        self.validated = patcher.start()
        self.addCleanup(patcher.stop)

    @contextlib.contextmanager
    def runtime(self, *args):
        self.events.append("runtime-enter")
        try:
            yield self.rt
        finally:
            self.events.append("runtime-exit")

    @contextlib.contextmanager
    def checkpoint(self, rt, sid, head, evidence):
        self.assertEqual((sid, head), ("source", "task-1"))
        self.events.append("checkpoint-enter")
        test = self

        class Checkpoint:
            id = "checkpoint-id"
            name = "checkpoint-name"

            def fork(self):
                test.events.append("fork")
                rt.values["fork"] = rt.values[sid]
                return "fork"

        try:
            yield Checkpoint()
        finally:
            self.events.append("checkpoint-exit")

    def run_fixture(self):
        return self.module.run("config", "context", "anchor", self.out, 18106,
                               runtime_factory=self.runtime, checkpoint_factory=self.checkpoint)

    def test_independent_branches_and_receiver(self):
        result = self.run_fixture()
        self.assertEqual(self.events, ["runtime-enter", "checkpoint-enter", "fork",
                                       "checkpoint-exit", "runtime-exit"])
        self.assertEqual([sid for sid, _ in self.rt.calls],
                         ["source", "source", "fork", "source", "fork", "source", "fork"])
        self.assertEqual(result["external"]["before"]["update_count"], 0)
        self.assertEqual(result["external"]["after"]["update_count"], 1)
        self.assertEqual(result["external"]["after"], result["external"]["after_fork"])
        self.assertEqual(json.loads((self.out / "run.json").read_text()), result)
        nonces = [text.split()[1] for _, text in self.rt.calls]
        self.assertEqual(len(set(nonces)), 7)
        self.assertNotIn(result["external"]["operation_id"], nonces)

    def test_bad_text_or_receipt_fails_and_cleans_up(self):
        base = self.out
        for bad in ("text", "receipt"):
            with self.subTest(bad=bad):
                self.out = base / bad
                self.out.mkdir()
                self.rt.bad = bad
                with self.assertRaises(ValueError):
                    self.run_fixture()
                self.assertEqual(self.events[-1], "runtime-exit")
                self.events.clear()
                self.rt.records.clear()
                self.rt.calls.clear()

    def test_rejected_turn_preserves_task_and_fixture_log(self):
        self.rt.bad = "text"
        with self.assertRaises(ValueError):
            self.run_fixture()
        nonce = self.rt.calls[0][1].split()[1]
        path = self.out / f"turn-{nonce}.json"
        self.assertTrue(path.is_file(), "failed turn evidence missing")
        captured = json.loads(path.read_text())
        self.assertEqual(captured["prompt"], self.rt.calls[0][1])
        self.assertEqual(captured["task"]["artifacts"][-1]["parts"][0]["text"],
                         "M14 stale baseline")
        self.assertEqual(json.loads(captured["fixture_log"].splitlines()[0])["operation"], nonce)

    def test_correlation_uses_typed_task_and_persists_final_raw_log(self):
        result = self.run_fixture()
        self.assertEqual(self.validated.call_count, 7)
        args = self.validated.call_args_list[0].args
        self.assertEqual(args[3:], ("WRITE baseline", "baseline"))
        self.assertEqual(args[0]["artifacts"][0]["parts"][0]["data"]["name"], "Bash")
        self.assertEqual((self.out / "fixture.log").read_text(), self.rt.logs())
        self.assertEqual(result["turns"][0]["receipt"]["value"], "baseline")


if __name__ == "__main__":
    unittest.main()
