import importlib.util
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2] / "platform" / "m8"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "managed"))
spec = importlib.util.spec_from_file_location("m8runner", ROOT / "managed" / "run.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


class RunnerTest(unittest.TestCase):
    def test_every_command_has_deadline(self):
        with patch.object(runner.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as call:
            runner.run(["kagent", "agent", "invoke"])
            self.assertIsNotNone(call.call_args.kwargs.get("timeout"))
        with self.assertRaises(subprocess.TimeoutExpired):
            runner.run([sys.executable, "-c", "import time; time.sleep(2)"], timeout=0.05)

    def test_stalled_port_forward_is_killed(self):
        class Process:
            killed = False
            def terminate(self): pass
            def wait(self, timeout):
                if not self.killed:
                    raise subprocess.TimeoutExpired("forward", timeout)
            def kill(self): self.killed = True
        proc = Process()
        self.assertFalse(runner.stop_forward(proc))
        self.assertTrue(proc.killed)

    def test_target_verification_compares_both_cluster_uids(self):
        calls = []
        def fake(args, data=None):
            calls.append(args)
            return "uid-a" if "caller" in args else "uid-b"
        with patch.object(runner, "run", fake):
            with self.assertRaisesRegex(RuntimeError, "UID"):
                runner.verify_cluster_uid(["kubectl", "caller"], ["kubectl", "kind"])
        self.assertEqual(len(calls), 2)

    def test_session_response_verified_before_evidence_write(self):
        session = {"session": {"id": "01a28513-65b8-7cee-8fb4-5fc8b4354a10",
                               "agent": {"ref": {"name": "m8-a", "namespace": "kagent"}}}}
        self.assertEqual(runner.session_id(session, "m8-a"), session["session"]["id"])

    def test_cleanup_continues_after_inventory_write_error(self):
        # An evidence filesystem failure must not prevent the callback that deletes the session.
        called = []
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(runner, "capture_actor_inventory", side_effect=OSError("disk")):
                errors = runner.capture_inventory_safely(Path(tmp), ["kubectl"], "config", "kind-x")
            called.append("delete-session")
        self.assertTrue(errors)
        self.assertEqual(called, ["delete-session"])

    def test_main_uses_frozen_target_and_tears_down_after_evidence_failures(self):
        for bad_file in ("session.json", "actors.txt", "invoke-stall", "actor-stall",
                         "session-delete-stall", "service-delete-stall"):
            with self.subTest(bad_file=bad_file), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                out = root / "evidence"
                out.mkdir()
                caller = root / "caller"
                caller.write_text("original")
                calls, objects = [], {}
                sid = "01a28513-65b8-7cee-8fb4-5fc8b4354a10"
                name = "m8-0123456789abcdef"
                original_write = Path.write_text
                def write(path, *args, **kwargs):
                    if path.parent == out and path.name == bad_file:
                        raise OSError("disk failure")
                    return original_write(path, *args, **kwargs)
                def fake(args, data=None, timeout=60):
                    calls.append(args)
                    if args[:3] == ["kind", "get", "clusters"]:
                        return "test\n"
                    if args[:3] == ["kind", "get", "kubeconfig"]:
                        caller.write_text("changed")
                        return "frozen"
                    if "config" in args and "view" in args:
                        return "https://same"
                    if "kube-system" in args:
                        return "same-uid"
                    if "create" in args and "-f" in args:
                        obj = json.loads(data)
                        obj["metadata"]["uid"] = "uid-" + obj["kind"]
                        objects[obj["kind"].lower()] = obj
                        return json.dumps(obj)
                    if "session" in args and "create" in args:
                        return json.dumps({"session": {"id": sid, "agent": {"ref": {"name": name, "namespace": "kagent"}}}})
                    if "invoke" in args:
                        if bad_file == "invoke-stall":
                            raise subprocess.TimeoutExpired(args, timeout)
                        from messages_fixture import PATCH
                        return json.dumps({"task": {"contextId": sid, "status": {"state": "TASK_STATE_COMPLETED"}, "artifacts": [{"parts": [{"text": PATCH}]}]}})
                    if "session" in args and "delete" in args:
                        if bad_file == "session-delete-stall":
                            raise subprocess.TimeoutExpired(args, timeout)
                        return json.dumps({"session": {"id": sid, "state": "RUNTIME_STATE_DELETED"}})
                    if args[0] == "kubectl-ate":
                        if bad_file == "actor-stall":
                            raise subprocess.TimeoutExpired(args, timeout)
                        return "inventory\n"
                    if "--raw" in args and "/services/" in " ".join(args) and bad_file == "service-delete-stall":
                        raise subprocess.TimeoutExpired(args, timeout)
                    if "logs" in args:
                        return "input_marker=True"
                    if "get" in args and "-o" in args and args[-1] == "json":
                        return json.dumps(objects[args[args.index("get") + 1]])
                    return "ok\n"
                class Forward:
                    def __init__(self, args, stdout, stderr):
                        stdout.write("Forwarding from 127.0.0.1:18088\n")
                        stdout.flush()
                    def poll(self): return None
                    def terminate(self): pass
                    def wait(self, timeout): return 0
                argv = ["run.py", str(caller), "kind-test", str(out)]
                check = subprocess.CompletedProcess([], 1, "", "code = NotFound")
                with patch.object(sys, "argv", argv), patch.object(runner, "run", fake), \
                     patch.object(runner.secrets, "token_hex", return_value="0123456789abcdef"), \
                     patch.object(runner.subprocess, "Popen", Forward), \
                     patch.object(runner.subprocess, "run", return_value=check), \
                     patch.object(Path, "write_text", write):
                    self.assertEqual(runner.main(), 1)
                self.assertTrue(any("session" in c and "delete" in c for c in calls))
                self.assertEqual(sum("--raw" in c for c in calls), 0 if bad_file == "session-delete-stall" else 6)
                mutation = [c for c in calls if "--raw" in c or ("create" in c and "-f" in c)]
                self.assertTrue(all(str(caller) not in c for c in mutation))
                frozen = [c[c.index("--kubeconfig") + 1] for c in mutation]
                self.assertEqual(len(set(frozen)), 1)
                self.assertFalse(Path(frozen[0]).exists())

    def test_actor_inventory_uses_direct_plugin_and_failure_is_not_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            calls = []
            def fake(args, data=None):
                calls.append(args)
                raise subprocess.CalledProcessError(1, args, stderr="connection refused")
            with patch.object(runner, "run", fake):
                self.assertFalse(runner.capture_actor_inventory(out, "/safe/config", "kind-test"))
            self.assertEqual(calls[0], ["kubectl-ate", "--kubeconfig", "/safe/config",
                                        "--context", "kind-test", "get", "actors", "-A"])
            self.assertFalse((out / "actors.txt").exists())
            self.assertIn("connection refused", (out / "actors.txt.error").read_text())

    def test_readiness_failure_collects_scoped_diagnostics_without_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            calls = []
            def fake(args, data=None):
                calls.append(args)
                return "diagnostic"
            with patch.object(runner, "run", fake):
                runner.capture_readiness(out, ["kubectl", "-n", "kagent"], "m8-test")
            self.assertTrue(any("agent/m8-test" in args for args in calls))
            self.assertTrue(any("deployment/m8-test" in args for args in calls))
            self.assertFalse(any("secret" in args for args in calls))
            self.assertTrue((out / "readiness-agent.txt").exists())

    def test_diagnostic_stall_attempts_both_conditions(self):
        calls = []
        def stalled(args, data=None):
            calls.append(args)
            raise subprocess.TimeoutExpired(args, 1)
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner, "run", stalled):
            runner.capture_readiness(Path(tmp), ["kubectl"], "m8-test")
            self.assertEqual(len(calls), 2)
            self.assertIn("timed out", (Path(tmp) / "readiness-agent.txt.error").read_text())

    def test_command_error_redacts_sensitive_lines(self):
        err = subprocess.CalledProcessError(1, ["kubectl"], stderr="Error: timed out\napiKey: private-value\n")
        self.assertIn("timed out", runner.safe_error(err))
        self.assertNotIn("private-value", runner.safe_error(err))
        self.assertIn("timed out", runner.safe_error(subprocess.TimeoutExpired(["private"], 1)))

    def test_kubectl_raw_delete_sends_uid_precondition(self):
        received = []
        class Handler(BaseHTTPRequestHandler):
            def do_DELETE(self):
                if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                    chunks = []
                    while True:
                        size = int(self.rfile.readline().strip().split(b";")[0], 16)
                        if not size:
                            self.rfile.readline()
                            break
                        chunks.append(self.rfile.read(size))
                        self.rfile.read(2)
                    body = b"".join(chunks)
                else:
                    body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                received.append((self.path, body))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"kind":"Status","apiVersion":"v1","status":"Success"}')
            def log_message(self, *args):
                pass
        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.write_text("apiVersion: v1\nkind: Config\nclusters:\n- name: fake\n  cluster:\n"
                              f"    server: http://127.0.0.1:{server.server_port}\n"
                              "contexts:\n- name: fake\n  context:\n    cluster: fake\n"
                              "    user: fake\ncurrent-context: fake\nusers:\n- name: fake\n  user: {}\n")
            options = {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": "test-uid"}}
            runner.raw_delete(["kubectl", "--kubeconfig", str(config), "--context", "fake"],
                              "/api/v1/namespaces/kagent/configmaps/m8-test", options)
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0][0], "/api/v1/namespaces/kagent/configmaps/m8-test")
        self.assertEqual(json.loads(received[0][1]), options)


if __name__ == "__main__":
    unittest.main()
