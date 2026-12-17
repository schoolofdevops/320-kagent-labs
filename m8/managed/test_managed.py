import importlib.util
import json
import sys
import threading
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "platform" / "m8"
sys.path.insert(0, str(ROOT))
from messages_fixture import PATCH


def load():
    path = ROOT / "managed" / "managed.py"
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location("managed", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ManagedTest(unittest.TestCase):
    def test_extract_requires_completed_matching_session_and_exact_text(self):
        module = load()
        self.assertIsNotNone(module, "managed implementation missing")
        task = {"task": {"contextId": "session", "status": {"state": "TASK_STATE_COMPLETED"},
                         "artifacts": [{"parts": [{"text": PATCH}]}]}}
        self.assertEqual(module.extract(task, "session"), PATCH)
        for change in (
            {"contextId": "other"},
            {"status": {"state": "TASK_STATE_FAILED"}},
            {"artifacts": [{"parts": [{"text": PATCH + "extra"}]}]},
            {"artifacts": [{"parts": [{"text": PATCH}, {"text": PATCH}]}]},
        ):
            altered = json.loads(json.dumps(task))
            altered["task"].update(change)
            with self.assertRaises(ValueError):
                module.extract(altered, "session")

    def test_resources_only_target_local_fixture(self):
        module = load()
        self.assertIsNotNone(module, "managed implementation missing")
        resources = module.resources("m8-0123456789abcdef", "fixture:test", "code")
        self.assertEqual({r["kind"] for r in resources}, {"ConfigMap", "Deployment", "Service", "Secret", "ModelConfig", "Agent"})
        model = next(r for r in resources if r["kind"] == "ModelConfig")
        self.assertEqual(model["spec"]["anthropic"], {"baseUrl": "http://m8-0123456789abcdef.kagent.svc.cluster.local:8080"})
        self.assertTrue(all(r["metadata"]["namespace"] == "kagent" for r in resources))
        self.assertTrue(all(r["metadata"]["labels"]["m8-run"] == "m8-0123456789abcdef" for r in resources))
        agent = next(r for r in resources if r["kind"] == "Agent")
        self.assertEqual(agent["spec"]["harnessRef"]["name"], "claude-default")

    def test_network_wrapper_reuses_fixture_handler(self):
        module = load()
        self.assertIsNotNone(module, "managed implementation missing")
        server = module.fixture_server(0)
        self.addCleanup(server.server_close)
        self.assertEqual(server.server_address[0], "0.0.0.0")
        self.assertIs(server.RequestHandlerClass, module.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_port}/v1/messages",
            data=b'{"stream":true,"messages":[{"content":"M8-SYNTHETIC-REVIEWER"}]}',
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=3) as response:
            events = response.read().decode()
        self.assertIn(json.dumps(PATCH), events)

    def test_delete_requires_owned_identity_and_uses_uid_precondition(self):
        module = load()
        self.assertIsNotNone(module, "managed implementation missing")
        obj = {"metadata": {"name": "m8-a", "namespace": "kagent",
                            "uid": "uid-1", "labels": {"m8-run": "m8-a"}}}
        self.assertEqual(module.delete_options(obj, "m8-a", "uid-1")["preconditions"]["uid"], "uid-1")
        for name, uid in (("m8-b", "uid-1"), ("m8-a", "uid-2")):
            with self.assertRaises(ValueError):
                module.delete_options(obj, name, uid)


if __name__ == "__main__":
    unittest.main()
