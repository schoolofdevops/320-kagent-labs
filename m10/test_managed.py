import importlib.util
import pathlib
import unittest

FILE = pathlib.Path(__file__).resolve().parents[1] / "platform/m10/managed.py"


class ManagedTest(unittest.TestCase):
    def test_projection_is_taken_from_matching_live_resources_and_task(self):
        import sys
        sys.path.insert(0, str(FILE.parent))
        spec = importlib.util.spec_from_file_location("m10run", FILE.parent / "run.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(hasattr(module, "project_route"), "live route projection missing")
        name = "m10-0123456789abcdef"
        agent = {"metadata": {"name": name}, "spec": {"harnessRef": {"name": "claude-default"},
                    "template": {"inline": {"modelConfig": {"name": name}}}}}
        config = {"metadata": {"name": name}, "spec": {"provider": "Anthropic",
                    "anthropic": {"baseUrl": f"http://{name}.kagent.svc.cluster.local:8080"}}}
        service = {"metadata": {"name": name}, "spec": {"ports": [{"port": 8080}]}}
        task = {"task": {"id": "abc", "contextId": "session", "status": {"state": "TASK_STATE_COMPLETED"},
                         "artifacts": [{"parts": [{"text": "Synthetic response"}]}]}}
        projection = module.project_route(agent, config, service, task, "session")
        self.assertEqual(projection["task_id"], "abc")
        self.assertEqual(projection["result"], "Synthetic response")
        self.assertEqual(projection["service"], name)
        config["metadata"]["name"] = "wrong"
        with self.assertRaises(ValueError):
            module.project_route(agent, config, service, task, "session")

    def test_forward_loss_hook_stops_only_supplied_process(self):
        import sys
        sys.path.insert(0, str(FILE.parent))
        spec = importlib.util.spec_from_file_location("m10run", FILE.parent / "run.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(hasattr(module, "simulate_forward_loss"), "forward-loss exercise not implemented")
        class Forward:
            stopped = False
            def terminate(self): self.stopped = True
            def wait(self, timeout): return 0
        forward = Forward()
        module.simulate_forward_loss(forward)
        self.assertTrue(forward.stopped)
    def test_resources_use_owned_gateway_and_secret(self):
        self.assertTrue(FILE.exists(), "managed resources missing")
        spec = importlib.util.spec_from_file_location("m10managed", FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        objects = module.resources("m10-test", "python:3.12.10-alpine", "fixture code")
        by_kind = {obj["kind"]: obj for obj in objects}
        self.assertEqual(set(by_kind), {"ConfigMap", "Secret", "Service", "Deployment",
                                       "ModelConfig", "Agent"})
        self.assertTrue(all(o["metadata"]["labels"]["m10-run"] == "m10-test" for o in objects))
        config = by_kind["ModelConfig"]["spec"]
        self.assertEqual(config["apiKeySecret"], "m10-test")
        self.assertEqual(config["anthropic"]["baseUrl"], "http://m10-test.kagent.svc.cluster.local:8080")
        self.assertEqual(by_kind["Agent"]["spec"]["harnessRef"]["name"], "claude-default")
        self.assertEqual(by_kind["Secret"]["stringData"]["ANTHROPIC_API_KEY"], "m10-synthetic-key")
        container = by_kind["Deployment"]["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(container["readinessProbe"]["httpGet"], {"path": "/ready", "port": 8080})

    def test_result_requires_completed_session(self):
        self.assertTrue(FILE.exists(), "managed resources missing")
        spec = importlib.util.spec_from_file_location("m10managed", FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        result = {"task": {"contextId": "session", "status": {"state": "TASK_STATE_COMPLETED"},
                           "artifacts": [{"parts": [{"text": "Synthetic response"}]}]}}
        self.assertEqual(module.extract(result, "session"), "Synthetic response")
        with self.assertRaises(ValueError):
            module.extract(result, "another")


if __name__ == "__main__":
    unittest.main()
