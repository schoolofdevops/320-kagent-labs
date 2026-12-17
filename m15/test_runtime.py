import importlib.util
import json
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

PATH = Path(__file__).resolve().parents[1] / "platform/m15/runtime.py"
spec = importlib.util.spec_from_file_location("m15_runtime", PATH)
runtime = importlib.util.module_from_spec(spec)
if PATH.exists():
    spec.loader.exec_module(runtime)


class RuntimeTests(unittest.TestCase):
    def test_session_create_and_send_use_request_scoped_user(self):
        name = "m15-0123456789abcdef"
        request = "11111111-1111-4111-8111-111111111111"
        user = name + "-11111111111141118111111111111111@example.invalid"
        agent = {"ref": {"name": name, "namespace": "kagent"}, "uid": "agent-uid"}
        task = {"id": "task", "contextId": "sid", "status": {"state": "TASK_STATE_COMPLETED"}}
        with tempfile.TemporaryDirectory() as directory:
            client = runtime.ManagedRuntime(["kubectl"], directory, 18118,
                                            {"run": name, "user": name + "@example.invalid"})
            client.agent_uid = "agent-uid"
            def create(args, **kwargs):
                intent = json.loads((Path(directory) / "journal.json").read_text())["pending"]
                self.assertEqual(intent["request"], request)
                self.assertEqual(args[args.index("--user-id") + 1], user)
                return json.dumps({"session": {"id": "sid", "agent": agent, "creator": user}})
            with patch.object(runtime.uuid, "uuid4", return_value=request), \
                 patch.object(runtime, "command", side_effect=create):
                self.assertEqual(client.create_session(), "sid")
            self.assertEqual(client.sessions["sid"]["request"], request)
            with patch.object(runtime, "rpc", side_effect=[{"task": task}, task]) as rpc:
                client.send("sid", "message")
                self.assertTrue(all(call.args[2] == user for call in rpc.call_args_list))

    def test_session_cleanup_uses_scoped_user_and_checks_creator(self):
        name = "m15-0123456789abcdef"
        request = "11111111-1111-4111-8111-111111111111"
        user = name + "-11111111111141118111111111111111@example.invalid"
        agent = {"ref": {"name": name, "namespace": "kagent"}, "uid": "uid"}
        client = runtime.ManagedRuntime.__new__(runtime.ManagedRuntime)
        client.api, client.base, client.agent, client.agent_uid = ["kagent", "--user-id", "old"], ["kubectl"], name, "uid"
        client.user = name + "@example.invalid"
        client.sessions = {"sid": {"id": "sid", "agent": agent, "request": request}}
        client._save = Mock()
        current = subprocess.CompletedProcess([], 0, json.dumps({"session": {"id": "sid", "agent": agent, "creator": "wrong"}}), "")
        with patch.object(runtime.subprocess, "run", return_value=current) as get:
            with self.assertRaises(ValueError):
                client.delete_session("sid")
            args = get.call_args.args[0]
            self.assertEqual(args[args.index("--user-id") + 1], user)
            self.assertIn("sid", client.sessions)
    def test_create_persists_random_marker_before_request(self):
        name = "m15-0123456789abcdef"
        obj = {"kind": "Agent", "metadata": {"name": name, "namespace": "kagent",
               "labels": {"m15-run": name}}}
        with tempfile.TemporaryDirectory() as directory:
            client = runtime.ManagedRuntime(["kubectl"], directory, 18115,
                                            {"run": name, "user": name + "@example.invalid"})
            def command(args, data=None, timeout=120):
                sent = json.loads(data)
                intent = json.loads((Path(directory) / "journal.json").read_text())["pending"]
                self.assertRegex(intent["marker"], r"^[0-9a-f]{64}$")
                self.assertEqual(sent["metadata"]["annotations"]["agenthub.example.invalid/m15-create"],
                                 intent["marker"])
                raise RuntimeError("cut after request")
            with patch.dict(sys.modules, {"resources": types.SimpleNamespace(resources=lambda _: [obj])}), \
                 patch.object(runtime, "command", side_effect=command):
                with self.assertRaisesRegex(RuntimeError, "cut after request"):
                    client.start()
    def test_cleanup_waits_for_descendants_after_deployment_is_gone(self):
        name = "m15-0123456789abcdef"
        with tempfile.TemporaryDirectory() as directory:
            client = runtime.ManagedRuntime(["kubectl"], directory, 18115,
                                            {"run": name, "user": name + "@example.invalid"})
            client.objects = [{"kind": "Deployment", "name": name, "uid": "deployment-uid"}]
            client._save()
            calls = []
            def command(args, data=None, timeout=120):
                calls.append(args)
                if "deployment" in args:
                    return ""
                self.assertEqual(json.loads((Path(directory) / "journal.json").read_text())["objects"],
                                 client.objects)
                self.assertIn("pods,replicasets", args)
                self.assertIn("m15-run=" + name, args)
                return json.dumps({"items": [{"kind": "Pod"}] if len(calls) == 2 else []})
            with patch.object(runtime, "command", side_effect=command), \
                 patch.object(runtime.time, "sleep"):
                client.cleanup()
            self.assertEqual(len(calls), 3)
            self.assertFalse(any("delete" in args for args in calls))
            self.assertEqual(json.loads((Path(directory) / "journal.json").read_text())["objects"], [])

    def test_descendant_lookup_error_retains_journal(self):
        name = "m15-0123456789abcdef"
        with tempfile.TemporaryDirectory() as directory:
            client = runtime.ManagedRuntime(["kubectl"], directory, 18115,
                                            {"run": name, "user": name + "@example.invalid"})
            client.objects = [{"kind": "Deployment", "name": name, "uid": "uid"}]
            client._save()
            with patch.object(runtime, "command", side_effect=["", subprocess.CalledProcessError(1, [])]):
                with self.assertRaises(subprocess.CalledProcessError):
                    client.cleanup()
            self.assertEqual(json.loads((Path(directory) / "journal.json").read_text())["objects"], client.objects)

    def test_descendant_timeout_retains_journal(self):
        name = "m15-0123456789abcdef"
        with tempfile.TemporaryDirectory() as directory:
            client = runtime.ManagedRuntime(["kubectl"], directory, 18115,
                                            {"run": name, "user": name + "@example.invalid"})
            client.objects = [{"kind": "Deployment", "name": name, "uid": "uid"}]
            client._save()
            with patch.object(runtime, "command", side_effect=["", json.dumps({"items": [{"kind": "Pod"}]})]), \
                 patch.object(runtime.time, "monotonic", side_effect=[0, 91]):
                with self.assertRaises(TimeoutError):
                    client.cleanup()
            self.assertEqual(json.loads((Path(directory) / "journal.json").read_text())["objects"], client.objects)

    def test_forward_timeout_is_bounded_and_closed(self):
        name = "m15-0123456789abcdef"
        obj = {"kind": "Agent", "metadata": {"name": name, "namespace": "kagent",
               "labels": {"m15-run": name}, "uid": "uid"}}
        proc = Mock()
        proc.poll.return_value = None
        with tempfile.TemporaryDirectory() as directory:
            client = runtime.ManagedRuntime(["kubectl"], directory, 18115,
                                            {"run": name, "user": name + "@example.invalid"})
            factory = types.SimpleNamespace(resources=lambda _: [obj])
            with patch.dict(sys.modules, {"resources": factory}), \
                 patch.object(runtime, "command", side_effect=lambda args, data=None, timeout=120:
                              json.dumps(obj) if data else ""), \
                 patch.object(runtime.subprocess, "Popen", return_value=proc), \
                 patch.object(runtime.time, "sleep") as sleep:
                try:
                    with self.assertRaisesRegex(TimeoutError, "port-forward"):
                        client.start()
                finally:
                    client.close_forward()
            self.assertEqual(sleep.call_count, 30)
            proc.terminate.assert_called_once()
            proc.wait.assert_called_once_with(timeout=10)

    def test_conflict_retry_rechecks_identity_and_confirms_absence(self):
        client = runtime.ManagedRuntime.__new__(runtime.ManagedRuntime)
        client.api, client.base, client.agent, client.agent_uid = ["kagent", "--user-id", "user"], ["kubectl"], "agent", "uid"
        client.user = "user"
        agent = {"ref": {"name": "agent", "namespace": "kagent"}, "uid": "uid"}
        client.sessions = {"sid": {"id": "sid", "agent": agent}}
        client._save = Mock()
        current = subprocess.CompletedProcess([], 0, json.dumps({"session": {"id": "sid", "agent": agent}}), "")
        absent = subprocess.CompletedProcess([], 1, "", "Error: get Session: rpc error: code = NotFound desc = Session not found")
        obj = {"metadata": {"name": "agent", "namespace": "kagent", "uid": "uid",
                            "labels": {"m15-run": "agent"}}}
        conflict = subprocess.CalledProcessError(1, [], stderr=runtime.DELETE_CONFLICT)
        deleted = {"session": {"id": "sid", "state": "RUNTIME_STATE_DELETED"}}
        with patch.object(runtime.subprocess, "run", side_effect=[current, current, absent]) as gets, \
             patch.object(runtime, "command", side_effect=[json.dumps(obj), conflict, json.dumps(obj),
                                                           json.dumps(deleted)]) as cmd, \
             patch.object(runtime.time, "sleep") as sleep:
            client.delete_session("sid")
        self.assertEqual(gets.call_count, 3)
        self.assertEqual(cmd.call_count, 4)
        sleep.assert_called_once()
        self.assertEqual(client.sessions, {})
        client._save.assert_called_once()

    def test_collector_failure_still_cleans_and_closes_forward(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            evidence = root / "evidence"
            evidence.mkdir()
            (root / "config").touch()
            anchor = {"run": "m12-0123456789abcdef", "user": "m12-0123456789abcdef@example.invalid",
                      "context": "kind-agenthub-test", "clusterUID": "uid"}
            (root / "anchor").write_text(json.dumps(anchor))
            def command(args, data=None, timeout=120):
                if "logs" in args:
                    raise RuntimeError("collector read")
                if args[:3] == ["kind", "get", "clusters"]:
                    return "agenthub-test\n"
                if args[:3] == ["kind", "get", "kubeconfig"]:
                    return "config"
                return "uid"
            with patch.object(runtime, "command", side_effect=command), \
                 patch.object(runtime.ManagedRuntime, "start"), \
                 patch.object(runtime.ManagedRuntime, "cleanup") as cleanup, \
                 patch.object(runtime.ManagedRuntime, "close_forward") as close:
                with self.assertRaisesRegex(RuntimeError, "collector read"):
                    with runtime.runtime(root / "config", "kind-agenthub-test", root / "anchor", evidence, 18115) as rt:
                        rt.logs(container="collector")
            cleanup.assert_called_once()
            close.assert_called_once()

    def test_owned_resources_include_harness_and_remote_mcp(self):
        name = "m15-0123456789abcdef"
        objects = [{"kind": kind, "metadata": {"name": name, "namespace": "kagent",
                    "labels": {"m15-run": name}}}
                   for kind in ("Agent", "Harness", "RemoteMCPServer")]
        self.assertEqual(runtime.validate_resources(objects, name), objects)
        for obj in objects:
            obj["metadata"]["uid"] = "uid"
            self.assertEqual(runtime.delete_options(obj, name, "uid")["preconditions"]["uid"], "uid")
            with self.assertRaises(ValueError):
                runtime.delete_options(obj, name, "replacement")

    def test_send_matches_get_task_and_propagates_traceparent(self):
        client = runtime.ManagedRuntime.__new__(runtime.ManagedRuntime)
        client.agent, client.user, client.port = "agent", "user", 18105
        client.sessions = {"session": {"id": "session"}}
        task = {"id": "task", "contextId": "session", "status": {"state": "TASK_STATE_COMPLETED"}}
        with patch.object(runtime, "rpc", side_effect=[{"task": task}, dict(task)]) as call:
            self.assertEqual(client.send("session", "read", traceparent="trace"), task)
        self.assertEqual(call.call_args_list[0].kwargs["traceparent"], "trace")
        with patch.object(runtime, "rpc", side_effect=[{"task": task}, {**task, "id": "other"}]):
            with self.assertRaises(ValueError):
                client.send("session", "read")

    def test_logs_selects_container(self):
        client = runtime.ManagedRuntime.__new__(runtime.ManagedRuntime)
        client.base, client.agent = ["kubectl", "--context", "test"], "m15-test"
        with patch.object(runtime, "command", return_value="log") as call:
            self.assertEqual(client.logs(container="collector"), "log")
        self.assertEqual(call.call_args.args[0][-2:], ["-c", "collector"])


if __name__ == "__main__":
    unittest.main()
