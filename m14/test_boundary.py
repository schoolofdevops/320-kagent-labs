import importlib.util
import pathlib
import sys
import tempfile
import unittest
import subprocess
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1] / "platform/m14"
sys.path.insert(0, str(ROOT))
import control

spec = importlib.util.spec_from_file_location("boundary", ROOT / "boundary.py")
boundary = importlib.util.module_from_spec(spec)
spec.loader.exec_module(boundary)

CP = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
FORK = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


class Runtime:
    port, user = 1234, "tester"
    base = ["kubectl", "--kubeconfig", "/private/config", "--context", "isolated"]

    def __init__(self):
        self.events = []

    def adopt(self, sid):
        self.events.append(("adopt", sid))

    def delete_session(self, sid):
        self.events.append(("delete_session", sid))


class FakeClient:
    def __init__(self, runtime):
        self.runtime = runtime
        self.pending = False
        self.requests = []
        self.deleted = False

    def create_checkpoint(self, sid, head, request):
        self.requests.append(request)
        if self.pending:
            self.pending = False
            raise control.ControlError("pending", "KAGENT_CHECKPOINT_SNAPSHOT_PENDING")
        return {"id": CP, "session_id": sid, "head_task_id": head,
                "name": "generated", "state": "CHECKPOINT_STATE_READY"}

    def get_checkpoint(self, cp):
        return {"id": cp, "session_id": "source", "head_task_id": "head",
                "name": "generated", "state": "CHECKPOINT_STATE_READY"}

    def fork(self, cp, request):
        self.runtime.events.append(("fork", cp, request))
        return {"id": FORK}

    def delete_checkpoint(self, cp):
        self.runtime.events.append(("delete_checkpoint", cp))
        self.deleted = True
        return {"checkpoint_id": cp}

    def list_checkpoints(self, sid):
        return [] if self.deleted else [{"id": CP}]


class BoundaryTest(unittest.TestCase):
    def setUp(self):
        self.runtime = Runtime()
        self.client = FakeClient(self.runtime)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.evidence = pathlib.Path(self.temp.name)

    def tags(self, base):
        return [] if self.client.deleted else [
            {"metadata": {"name": "checkpoint-" + CP, "uid": "uid", "atespace": "kagent"}}]

    def test_fork_adopt_and_ordered_cleanup_with_tag_verification(self):
        with patch.object(boundary.control, "Client", return_value=self.client), \
             patch.object(boundary, "list_tags", side_effect=self.tags):
            with boundary.checkpoint(self.runtime, "source", "head", self.evidence) as cp:
                self.assertEqual((cp.id, cp.name), (CP, "generated"))
                self.assertEqual(cp.fork(), FORK)
            self.assertEqual([e[0] for e in self.runtime.events],
                             ["fork", "adopt", "delete_session", "delete_checkpoint"])
            self.assertIn('"uid"', (self.evidence / "checkpoint.json").read_text())
            self.assertFalse((self.evidence / "checkpoint-active.json").exists())

    def test_retry_only_snapshot_pending_with_same_request(self):
        self.client.pending = True
        with patch.object(boundary.control, "Client", return_value=self.client), \
             patch.object(boundary, "list_tags", side_effect=self.tags), \
             patch.object(boundary.time, "sleep"):
            with boundary.checkpoint(self.runtime, "source", "head", self.evidence):
                pass
        self.assertEqual(len(self.client.requests), 2)
        self.assertEqual(self.client.requests[0], self.client.requests[1])

    def test_changed_tag_refuses_checkpoint_delete(self):
        def changed(base):
            calls.append(1)
            return [{"metadata": {"name": "checkpoint-" + CP, "uid": str(len(calls)), "atespace": "kagent"}}]
        calls = []
        with patch.object(boundary.control, "Client", return_value=self.client), \
             patch.object(boundary, "list_tags", side_effect=changed):
            with self.assertRaises(Exception):
                with boundary.checkpoint(self.runtime, "source", "head", self.evidence):
                    pass
        self.assertFalse(self.client.deleted)

    def test_failed_fork_cleanup_does_not_delete_checkpoint(self):
        def fail(sid):
            raise RuntimeError("not confirmed")
        self.runtime.delete_session = fail
        with patch.object(boundary.control, "Client", return_value=self.client), \
             patch.object(boundary, "list_tags", side_effect=self.tags):
            with self.assertRaises(Exception):
                with boundary.checkpoint(self.runtime, "source", "head", self.evidence) as cp:
                    cp.fork()
        self.assertFalse(self.client.deleted)

    def test_tag_list_empty_object_and_explicit_scope(self):
        result = subprocess.CompletedProcess([], 0, stdout="{}", stderr="")
        with patch.object(boundary.subprocess, "run", return_value=result) as run:
            self.assertEqual(boundary.list_tags(self.runtime.base), [])
        self.assertEqual(run.call_args.args[0], [
            "kubectl-ate", "--kubeconfig", "/private/config", "--context", "isolated",
            "get", "tags", "-A", "-o", "json"])

    def test_unconfirmed_create_error_never_retried(self):
        def fail(*args):
            self.client.requests.append(args[-1])
            raise control.ControlError("ambiguous", "OTHER")
        self.client.create_checkpoint = fail
        with patch.object(boundary.control, "Client", return_value=self.client):
            with self.assertRaises(control.ControlError):
                with boundary.checkpoint(self.runtime, "source", "head", self.evidence):
                    pass
        self.assertEqual(len(self.client.requests), 1)
        self.assertIn("create_requested", (self.evidence / "checkpoint.json").read_text())
        self.assertTrue((self.evidence / "checkpoint-active.json").exists())

    def test_tag_still_present_after_delete_is_failure(self):
        tag = [{"metadata": {"name": "checkpoint-" + CP, "uid": "uid", "atespace": "kagent"}}]
        with patch.object(boundary.control, "Client", return_value=self.client), \
             patch.object(boundary, "list_tags", return_value=tag):
            with self.assertRaisesRegex(RuntimeError, "absence"):
                with boundary.checkpoint(self.runtime, "source", "head", self.evidence):
                    pass
        self.assertIn("checkpoint_deleted", (self.evidence / "checkpoint.json").read_text())
        self.assertTrue((self.evidence / "checkpoint-active.json").exists())

    def test_checkpoint_still_listed_after_delete_retains_guard(self):
        self.client.list_checkpoints = lambda sid: [{"id": CP}]
        with patch.object(boundary.control, "Client", return_value=self.client), \
             patch.object(boundary, "list_tags", side_effect=self.tags):
            with self.assertRaisesRegex(RuntimeError, "checkpoint absence"):
                with boundary.checkpoint(self.runtime, "source", "head", self.evidence):
                    pass
        self.assertTrue((self.evidence / "checkpoint-active.json").exists())

    def test_fork_transport_failure_does_not_delete_checkpoint(self):
        def fail(*args):
            raise OSError("lost response")
        self.client.fork = fail
        with patch.object(boundary.control, "Client", return_value=self.client), \
             patch.object(boundary, "list_tags", side_effect=self.tags):
            with self.assertRaisesRegex(RuntimeError, "uncertain"):
                with boundary.checkpoint(self.runtime, "source", "head", self.evidence) as cp:
                    cp.fork()
        self.assertFalse(self.client.deleted)
        self.assertIn('"requested"', (self.evidence / "checkpoint.json").read_text())
        self.assertTrue((self.evidence / "checkpoint-active.json").exists())

    def test_active_guard_exists_before_create_and_is_exclusive(self):
        def create(sid, head, request):
            import json
            guard = json.loads((self.evidence / "checkpoint-active.json").read_text())
            self.assertEqual((guard["session_id"], guard["head_task_id"], guard["create_request_id"]),
                             (sid, head, request))
            raise OSError("lost response")
        self.client.create_checkpoint = create
        with patch.object(boundary.control, "Client", return_value=self.client):
            with self.assertRaises(OSError):
                with boundary.checkpoint(self.runtime, "source", "head", self.evidence):
                    pass
            with self.assertRaises(FileExistsError):
                with boundary.checkpoint(self.runtime, "source", "head", self.evidence):
                    pass


if __name__ == "__main__":
    unittest.main()
