import importlib.util
import pathlib
import subprocess
import sys
import unittest

path = pathlib.Path(__file__).resolve().parents[1] / "platform/m12/managed.py"
spec = importlib.util.spec_from_file_location("m12_managed", path)
try:
    managed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(managed)
except FileNotFoundError:
    managed = None


class ManagedTests(unittest.TestCase):
    def test_run_entrypoint_imports_without_m10_module_collision(self):
        run = path.with_name("run.py")
        result = subprocess.run([sys.executable, str(run)], text=True, capture_output=True)
        self.assertNotIn("ImportError", result.stderr)
        self.assertIn("usage:", result.stderr)

    def test_target_argument_and_interactive_completion_contract(self):
        run = path.with_name("run.py")
        result = subprocess.run([sys.executable, str(run), "--help"], text=True, capture_output=True)
        self.assertEqual(result.returncode, 0)
        self.assertIn("CONTEXT", result.stdout)
        self.assertIn("--lost-reply", result.stdout)

    def test_completion_requires_staging_and_matching_ids(self):
        self.assertTrue(hasattr(managed, "completed"), "completion verification not implemented")
        task = {"id": "task-1", "contextId": "session-1",
                "status": {"state": "TASK_STATE_COMPLETED"},
                "artifacts": [{"parts": [{"data": {"name": "ask_user"}}]},
                              {"parts": [{"text": 'Release environment: [{"answer":["staging"],"question":"Which release environment?"}]'}]}]}
        managed.completed(task, "task-1", "session-1")
        for wrong in ("not staging", 'Release environment: [{"answer":["not staging"],"question":"Which release environment?"}]',
                      'Release environment: [{"answer":["staging"],"question":"Wrong?"}]'):
            task["artifacts"][1]["parts"][0]["text"] = wrong
            with self.assertRaises(ValueError):
                managed.completed(task, "task-1", "session-1")
        task["artifacts"] = [{"parts": [{"data": {"answer": "staging"}}]}]
        task["history"] = [{"parts": [{"text": "staging"}]}]
        with self.assertRaises(ValueError):
            managed.completed(task, "task-1", "session-1")

    def test_send_request_uses_session_and_unique_message(self):
        self.assertIsNotNone(managed, "managed helpers not implemented")
        self.assertTrue(hasattr(managed, "send_request"), "send request not implemented")
        request = managed.send_request("session-1", "message-1")
        self.assertEqual(request["method"], "SendMessage")
        self.assertEqual(request["params"]["message"]["contextId"], "session-1")
        self.assertEqual(request["params"]["message"]["messageId"], "message-1")

    def test_paused_response_requires_extension_and_matching_session(self):
        self.assertIsNotNone(managed, "managed helpers not implemented")
        uri = "https://kagent.dev/extensions/hitl/v1"
        task = {"id": "task-1", "contextId": "session-1", "status": {
            "state": "TASK_STATE_INPUT_REQUIRED", "message": {
                "extensions": [uri], "metadata": {uri: {
                    "type": "ask_user_request", "id": "question-1",
                    "questions": [{"question": "Which release environment?"}]}}}}}
        self.assertEqual(managed.paused(task, "session-1")["question_id"], "question-1")
        with self.assertRaises(ValueError):
            managed.paused(task, "other-session")

    def test_uid_mismatch_refuses_delete(self):
        self.assertIsNotNone(managed, "managed helpers not implemented")
        obj = {"metadata": {"name": "m12-test", "namespace": "kagent",
                            "uid": "replacement", "labels": {"m12-run": "m12-test"}}}
        with self.assertRaises(ValueError):
            managed.delete_options(obj, "m12-test", "original")

    def test_recovery_requires_run_session_and_cluster_identity(self):
        self.assertTrue(hasattr(managed, "validate_recovery"), "recovery guard not implemented")
        target = {"context": "kind-demo", "clusterUID": "cluster-1",
                  "run": "m12-0123456789abcdef", "user": "m12-0123456789abcdef@example.invalid"}
        session = {"id": "01234567-0123-0123-0123-0123456789ab",
                   "agent": {"uid": "agent-1", "ref": {"name": target["run"], "namespace": "kagent"}}}
        managed.validate_recovery(target, session, "cluster-1", "agent-1")
        with self.assertRaises(ValueError):
            managed.validate_recovery(target, session, "other", "agent-1")

    def test_recovery_receipt_must_belong_to_session(self):
        self.assertTrue(hasattr(managed, "validate_deletion"), "deletion receipt guard not implemented")
        managed.validate_deletion({"id": "one", "state": "RUNTIME_STATE_DELETED"}, "one")
        with self.assertRaises(ValueError):
            managed.validate_deletion({"id": "other", "state": "RUNTIME_STATE_DELETED"}, "one")

    def test_event_counts_reject_duplicate_send(self):
        self.assertTrue(hasattr(managed, "verify_events"), "event count guard not implemented")
        events = [{"outcome": "denied", "method": "invalid"},
                  {"outcome": "forwarded", "method": "SendMessage"},
                  {"outcome": "forwarded", "method": "SendMessage"},
                  {"outcome": "forwarded", "method": "GetTask"}]
        managed.verify_events(events)
        with self.assertRaises(ValueError):
            managed.verify_events(events + [events[1]])


if __name__ == "__main__":
    unittest.main()
