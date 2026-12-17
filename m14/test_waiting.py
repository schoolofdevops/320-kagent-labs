import importlib.util
import io
import json
import pathlib
import tempfile
import unittest
from contextlib import contextmanager, redirect_stdout


PATH = pathlib.Path(__file__).resolve().parents[1] / "platform/m14/waiting.py"
spec = importlib.util.spec_from_file_location("waiting", PATH)
waiting = importlib.util.module_from_spec(spec)
spec.loader.exec_module(waiting)


class WaitingTest(unittest.TestCase):
    def test_run_orders_probe_continuation_boundary_and_cleanup(self):
        events = []
        uri = "https://kagent.dev/extensions/hitl/v1"
        paused = {"id": "task", "contextId": "session", "status": {
            "state": "TASK_STATE_INPUT_REQUIRED", "message": {"extensions": [uri],
            "metadata": {uri: {"type": "ask_user_request", "id": "question",
                               "questions": [{"question": "Which release environment?"}]}}}}}
        done = {"id": "task", "contextId": "session", "status": {"state": "TASK_STATE_COMPLETED"},
                "artifacts": [{"parts": [{"text": 'Release environment: [{"answer": ["staging"], "question": "Which release environment?"}]'}]}]}
        class Rejected(Exception):
            reason = "rpc error: code = FailedPrecondition desc = checkpoint requires a terminal task: failed precondition"
        class Control:
            def create_checkpoint(self, *args):
                self_outer.assertEqual(json.loads((pathlib.Path(temp) / "paused.json").read_text()), paused)
                events.append("probe")
                raise Rejected()
            def list_checkpoints(self, session):
                events.append("list")
                return []
        class TaskClient:
            def start(self, text):
                events.append("start")
                return paused
            def continue_task(self, *, answer):
                self_answer.append(answer)
                events.append("continue")
                return done
            def get_task(self):
                events.append("get")
                return done
        self_answer = []
        self_outer = self
        @contextmanager
        def runtime(*args, resource_factory):
            self.assertIs(resource_factory, waiting.factory)
            class RT:
                port, user, agent, base = 18107, "user", "agent", []
                def create_session(self):
                    return "session"
            events.append("runtime-enter")
            yield RT()
            events.append("runtime-exit")
        @contextmanager
        def boundary(rt, sid, task, evidence):
            events.append("boundary-enter")
            class CP:
                id, name = "checkpoint", "name"
            yield CP()
            events.append("boundary-exit")
        with tempfile.TemporaryDirectory() as temp:
            output = io.StringIO()
            with redirect_stdout(output):
                result = waiting.run("config", "context", "anchor", temp,
                    runtime_factory=runtime, checkpoint_factory=boundary,
                    control_factory=lambda *args: Control(),
                    task_client_factory=lambda *args, **kwargs: TaskClient(),
                    rejection_type=Rejected)
            self.assertFalse((pathlib.Path(temp) / "checkpoint-active.json").exists())
            self.assertIn("checkpoint requires a terminal task", output.getvalue())
            self.assertIn("TASK_STATE_INPUT_REQUIRED", output.getvalue())
            self.assertIn("TASK_STATE_COMPLETED", output.getvalue())
            self.assertIn("checkpoint", output.getvalue())
            self.assertIn("cleanup confirmed", output.getvalue())
        self.assertEqual(self_answer, [["staging"]])
        self.assertEqual(result["checkpoint"]["id"], "checkpoint")
        self.assertEqual(events, ["runtime-enter", "start", "probe", "list", "continue", "get",
                                  "boundary-enter", "boundary-exit", "runtime-exit"])

    def test_probe_records_unexpected_success_without_removing_marker(self):
        class Control:
            def create_checkpoint(self, *args):
                return {"id": "unexpected"}
        with tempfile.TemporaryDirectory() as temp:
            marker = pathlib.Path(temp) / "checkpoint-active.json"
            with self.assertRaises(RuntimeError):
                waiting.waiting_probe(Control(), "s", "t", marker, lambda exc: False)
            self.assertEqual(__import__("json").loads(marker.read_text())["checkpoint"]["id"], "unexpected")

    def test_probe_requires_specific_rejection_and_empty_independent_list(self):
        events = []
        class Rejection(Exception):
            reason = "KAGENT_CHECKPOINT_SNAPSHOT_PENDING"
        class Control:
            def create_checkpoint(self, *args):
                events.append("create")
                raise Rejection()
            def list_checkpoints(self, session):
                events.append("list")
                return []
        result = waiting.probe_waiting(Control(), "session", "task", "request",
                                       lambda pending: events.append(("pending", pending)),
                                       lambda exc: isinstance(exc, Rejection))
        self.assertEqual(result["reason"], "KAGENT_CHECKPOINT_SNAPSHOT_PENDING")
        self.assertEqual(events, [("pending", True), "create", "list", ("pending", False)])

    def test_probe_retains_pending_on_unknown_or_nonempty(self):
        for outcome in ("timeout", "present"):
            states = []
            class Control:
                def create_checkpoint(self, *args):
                    if outcome == "timeout":
                        raise TimeoutError()
                    raise ValueError("rejected")
                def list_checkpoints(self, session):
                    return [{"id": "existing"}]
            with self.assertRaises(Exception):
                waiting.probe_waiting(Control(), "s", "t", "r", states.append,
                                      lambda exc: isinstance(exc, ValueError))
            self.assertEqual(states, [True])

    def test_factory_relabels_all_m12_ownership_and_preserves_fixture(self):
        objects = waiting.factory("m14-0123456789abcdef")
        for obj in objects:
            self.assertEqual(obj["metadata"]["labels"], {"m14-run": "m14-0123456789abcdef"})
        service = next(obj for obj in objects if obj["kind"] == "Service")
        deployment = next(obj for obj in objects if obj["kind"] == "Deployment")
        self.assertEqual(service["spec"]["selector"], {"m14-run": "m14-0123456789abcdef"})
        self.assertEqual(deployment["spec"]["selector"]["matchLabels"], service["spec"]["selector"])
        self.assertEqual(deployment["spec"]["template"]["metadata"]["labels"], service["spec"]["selector"])
        agent = next(obj for obj in objects if obj["kind"] == "Agent")
        self.assertEqual(agent["spec"]["harnessRef"]["name"], "kagent-default")

if __name__ == "__main__":
    unittest.main()
