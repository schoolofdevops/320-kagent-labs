import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PATH = Path(__file__).resolve().parents[2] / "platform/m14/workload/runtime.py"
spec = importlib.util.spec_from_file_location("m14_runtime", PATH)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)


class RuntimeTests(unittest.TestCase):
    def delete_client(self):
        client = module.ManagedRuntime.__new__(module.ManagedRuntime)
        client.api, client.base, client.agent, client.agent_uid = ["kagent"], ["kubectl"], "agent", "uid"
        agent = {"ref": {"name": "agent", "namespace": "kagent"}, "uid": "uid"}
        client.sessions = {"sid": {"id": "sid", "agent": agent}}
        client._save = lambda: None
        current = subprocess.CompletedProcess([], 0, json.dumps({"session": {"id": "sid", "agent": agent}}), "")
        absent = subprocess.CompletedProcess([], 1, "", "Error: get Session: rpc error: code = NotFound desc = Session not found\n")
        obj = {"metadata": {"name": "agent", "namespace": "kagent", "uid": "uid",
                            "labels": {"m14-run": "agent"}}}
        deleted = {"session": {"id": "sid", "state": "RUNTIME_STATE_DELETED"}}
        conflict = subprocess.CalledProcessError(1, ["kagent"], stderr=(
            "Error: delete Session: work is active or pending; stop active turns or use --force, "
            "and retry any pending lifecycle operation: rpc error: code = Aborted desc = "
            "begin Session operation: session has an active checkpoint or idle lifecycle operation: resource conflict\n"))
        return client, current, absent, obj, deleted, conflict

    def test_conflict_retry_rechecks_session_and_agent(self):
        client, current, absent, obj, deleted, conflict = self.delete_client()
        with patch.object(module.subprocess, "run", side_effect=[current, current, absent]) as get, \
             patch.object(module, "command", side_effect=[json.dumps(obj), conflict, json.dumps(obj),
                                                           json.dumps(deleted)]) as command, \
             patch.object(module.time, "monotonic", side_effect=[0, 1, 2]), \
             patch.object(module.time, "sleep") as sleep:
            client.delete_session("sid")
        self.assertEqual(get.call_count, 3)
        self.assertEqual(command.call_count, 4)
        sleep.assert_called_once()
        self.assertEqual(client.sessions, {})

    def test_conflict_retry_rejects_changed_agent_uid(self):
        client, current, _, obj, _, conflict = self.delete_client()
        changed = json.loads(json.dumps(obj))
        changed["metadata"]["uid"] = "replacement"
        with patch.object(module.subprocess, "run", side_effect=[current, current]), \
             patch.object(module, "command", side_effect=[json.dumps(obj), conflict, json.dumps(changed)]) as command, \
             patch.object(module.time, "monotonic", side_effect=[0, 1, 2]), \
             patch.object(module.time, "sleep"):
            with self.assertRaisesRegex(ValueError, "identity changed"):
                client.delete_session("sid")
        self.assertEqual(command.call_count, 3)
        self.assertIn("sid", client.sessions)

    def test_conflict_retry_rejects_changed_session_agent(self):
        client, current, _, obj, _, conflict = self.delete_client()
        changed = json.loads(current.stdout)
        changed["session"]["agent"]["uid"] = "replacement"
        other = subprocess.CompletedProcess([], 0, json.dumps(changed), "")
        with patch.object(module.subprocess, "run", side_effect=[current, other]), \
             patch.object(module, "command", side_effect=[json.dumps(obj), conflict]) as command, \
             patch.object(module.time, "monotonic", side_effect=[0, 1]), \
             patch.object(module.time, "sleep"):
            with self.assertRaisesRegex(ValueError, "session identity mismatch"):
                client.delete_session("sid")
        self.assertEqual(command.call_count, 2)
        self.assertIn("sid", client.sessions)

    def test_other_delete_error_is_not_retried(self):
        client, current, _, obj, _, _ = self.delete_client()
        error = subprocess.CalledProcessError(1, ["kagent"], stderr="other failure")
        with patch.object(module.subprocess, "run", return_value=current) as get, \
             patch.object(module, "command", side_effect=[json.dumps(obj), error]), \
             patch.object(module.time, "sleep") as sleep:
            with self.assertRaises(subprocess.CalledProcessError):
                client.delete_session("sid")
        self.assertEqual(get.call_count, 1)
        sleep.assert_not_called()
        self.assertIn("sid", client.sessions)

    def test_conflict_retry_is_bounded(self):
        client, current, _, obj, _, conflict = self.delete_client()
        with patch.object(module.subprocess, "run", return_value=current) as get, \
             patch.object(module, "command", side_effect=[json.dumps(obj), conflict]), \
             patch.object(module.time, "monotonic", side_effect=[0, 31]), \
             patch.object(module.time, "sleep") as sleep:
            with self.assertRaises(subprocess.CalledProcessError):
                client.delete_session("sid")
        self.assertEqual(get.call_count, 1)
        sleep.assert_not_called()
        self.assertIn("sid", client.sessions)

    def test_resources_use_local_synthetic_claude_endpoint(self):
        objects = module.resources("m14-0123456789abcdef", "fixture code")
        by_kind = {o["kind"]: o for o in objects}
        self.assertEqual(by_kind["Agent"]["spec"]["harnessRef"]["name"], "claude-default")
        self.assertEqual(by_kind["ModelConfig"]["spec"]["anthropic"]["baseUrl"],
                         "http://m14-0123456789abcdef.kagent.svc.cluster.local:8080")
        self.assertEqual(by_kind["Deployment"]["spec"]["template"]["spec"]["containers"][0]
                         ["readinessProbe"]["httpGet"]["path"], "/ready")
        self.assertTrue(all(o["metadata"]["labels"]["m14-run"] == "m14-0123456789abcdef"
                            for o in objects))

    def test_send_checks_independent_current_task_and_session(self):
        client = module.ManagedRuntime.__new__(module.ManagedRuntime)
        client.agent, client.user, client.port = "agent", "user", 18105
        client.sessions = {"session": {"id": "session"}}
        response = {"task": {"id": "task", "contextId": "session",
                             "status": {"state": "TASK_STATE_COMPLETED"}}}
        current = response["task"].copy()
        with patch.object(module, "rpc", side_effect=[response, current]) as call:
            self.assertEqual(client.send("session", "read"), current)
        self.assertEqual(call.call_args_list[1].args[3:], ("GetTask", {"id": "task"}))
        with patch.object(module, "rpc", side_effect=[response, {**current, "contextId": "other"}]):
            with self.assertRaises(ValueError):
                client.send("session", "read")

    def test_cleanup_rejects_changed_uid(self):
        obj = {"metadata": {"name": "m14-0123456789abcdef", "namespace": "kagent",
                            "uid": "new", "labels": {"m14-run": "m14-0123456789abcdef"}}}
        with self.assertRaises(ValueError):
            module.delete_options(obj, "m14-0123456789abcdef", "old")

    def test_anchor_must_match_context_and_cluster(self):
        anchor = {"run": "m12-0123456789abcdef", "user": "m12-0123456789abcdef@example.invalid",
                  "context": "kind-agenthub-isolated-16kfk1ug", "clusterUID": "uid"}
        module.validate_anchor(anchor, anchor["context"], "uid")
        with self.assertRaises(ValueError):
            module.validate_anchor(anchor, anchor["context"], "different")

    def test_anchor_accepts_other_dedicated_kind_and_rejects_shared(self):
        anchor = {"run": "m12-0123456789abcdef", "user": "m12-0123456789abcdef@example.invalid",
                  "context": "kind-agenthub-lab-123", "clusterUID": "uid"}
        module.validate_anchor(anchor, anchor["context"], "uid")
        anchor["context"] = "kind-agenthub"
        with self.assertRaises(ValueError):
            module.validate_anchor(anchor, anchor["context"], "uid")

    def test_resource_factory_is_accepted_by_context_manager(self):
        import inspect
        param = inspect.signature(module.runtime).parameters["resource_factory"]
        self.assertEqual(param.kind, inspect.Parameter.KEYWORD_ONLY)
        self.assertIsNone(param.default)

    def test_factory_objects_must_be_owned_before_create(self):
        bad = {"kind": "Agent", "metadata": {"name": "foreign", "namespace": "kagent",
               "labels": {"m14-run": "m14-0123456789abcdef"}}}
        with self.assertRaises(ValueError):
            module.validate_resources([bad], "m14-0123456789abcdef")

    def test_active_checkpoint_blocks_cleanup_before_deletion(self):
        with tempfile.TemporaryDirectory() as directory:
            client = module.ManagedRuntime.__new__(module.ManagedRuntime)
            client.out = Path(directory)
            (client.out / "checkpoint-active.json").write_text("{}")
            client.pending = None
            client.sessions = {"session": {"id": "session"}}
            client.objects = []
            with patch.object(client, "delete_session") as delete, patch.object(client, "_save"):
                with self.assertRaisesRegex(ValueError, "checkpoint"):
                    client.cleanup()
                delete.assert_not_called()

    def test_route_not_found_never_confirms_session_absence(self):
        client = module.ManagedRuntime.__new__(module.ManagedRuntime)
        client.api, client.sessions = ["kagent"], {"requested-id": {"id": "requested-id"}}
        client._save = lambda: self.fail("ambiguous failure removed session ownership")
        result = subprocess.CompletedProcess([], 1, "", "Error: get Session: rpc error: code = NotFound desc = controller route not found\n")
        with patch.object(module.subprocess, "run", return_value=result) as run:
            with self.assertRaisesRegex(ValueError, "inconclusive"):
                client.delete_session("requested-id")
            self.assertEqual(run.call_args.args[0][-1], "requested-id")

    def test_exact_session_not_found_confirms_requested_id_only(self):
        client = module.ManagedRuntime.__new__(module.ManagedRuntime)
        client.api, client.sessions = ["kagent"], {"requested-id": {"id": "requested-id"}}
        client._save = lambda: None
        result = subprocess.CompletedProcess([], 1, "", "Error: get Session: rpc error: code = NotFound desc = Session not found\n")
        with patch.object(module.subprocess, "run", return_value=result) as run:
            client.delete_session("requested-id")
            self.assertEqual(run.call_args.args[0][-1], "requested-id")
            self.assertEqual(client.sessions, {})

    def test_route_error_after_delete_retains_ownership(self):
        client = module.ManagedRuntime.__new__(module.ManagedRuntime)
        client.api, client.base, client.agent, client.agent_uid = ["kagent"], ["kubectl"], "agent", "uid"
        agent = {"ref": {"name": "agent", "namespace": "kagent"}, "uid": "uid"}
        client.sessions = {"sid": {"id": "sid", "agent": agent}}
        client._save = lambda: self.fail("ambiguous absence was recorded")
        current = subprocess.CompletedProcess([], 0, json.dumps({"session": {"id": "sid", "agent": agent}}), "")
        ambiguous = subprocess.CompletedProcess([], 1, "", "Error: get Session: rpc error: code = NotFound desc = controller route not found\n")
        obj = {"metadata": {"name": "agent", "namespace": "kagent", "uid": "uid",
                            "labels": {"m14-run": "agent"}}}
        deleted = {"session": {"id": "sid", "state": "RUNTIME_STATE_DELETED"}}
        with patch.object(module.subprocess, "run", side_effect=[current, ambiguous]), \
             patch.object(module, "command", side_effect=[json.dumps(obj), json.dumps(deleted)]):
            with self.assertRaisesRegex(ValueError, "absence unconfirmed"):
                client.delete_session("sid")
        self.assertIn("sid", client.sessions)

    def test_adopt_checks_session_agent_before_tracking(self):
        client = module.ManagedRuntime.__new__(module.ManagedRuntime)
        client.agent, client.agent_uid = "m14-test", "uid"
        client.sessions, client.api = {}, ["kagent"]
        client._save = lambda: None
        session = {"id": "id", "agent": {"ref": {"name": "m14-test", "namespace": "kagent"},
                                        "uid": "uid"}}
        with patch.object(module, "command", return_value=json.dumps({"session": session})):
            client.adopt("id")
        self.assertIn("id", client.sessions)
        session["agent"]["uid"] = "other"
        with patch.object(module, "command", return_value=json.dumps({"session": session})):
            with self.assertRaises(ValueError):
                client.adopt("id")


if __name__ == "__main__":
    unittest.main()
