import importlib.util
from pathlib import Path
import unittest

PATH = Path(__file__).resolve().parents[1] / "platform/m15/resources.py"
module = None
if PATH.exists():
    spec = importlib.util.spec_from_file_location("m15_resources", PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

NAME = "m15-0123456789abcdef"


class ResourcesTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(module, "M15 resource generator not implemented")
        self.items = module.resources(NAME, fixture_code="fixture code", collector_code="collector code")
        self.by_kind = {item["kind"]: item for item in self.items}

    def test_identity_and_run_name_validation(self):
        self.assertEqual(len(self.items), 8)
        self.assertEqual(set(self.by_kind), {"ConfigMap", "Secret", "Service", "Deployment",
                         "ModelConfig", "RemoteMCPServer", "Harness", "Agent"})
        for item in self.items:
            self.assertEqual(item["metadata"], {"name": NAME, "namespace": "kagent",
                                               "labels": {"m15-run": NAME}})
        for invalid in ("m15-0123456789abcdeF", "m15-0123", "m13-0123456789abcdef",
                        NAME + "-extra", NAME + "\n"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                module.resources(invalid, fixture_code="", collector_code="")

    def test_deployment_and_service_use_both_scripts(self):
        self.assertEqual(self.by_kind["ConfigMap"]["data"],
                         {"fixture.py": "fixture code", "collector.py": "collector code"})
        deploy = self.by_kind["Deployment"]["spec"]
        self.assertEqual(deploy["selector"]["matchLabels"], {"m15-run": NAME})
        pod = deploy["template"]
        self.assertEqual(pod["metadata"]["labels"], {"m15-run": NAME})
        containers = {x["name"]: x for x in pod["spec"]["containers"]}
        self.assertEqual(set(containers), {"fixture", "collector"})
        for name, port in (("fixture", 8080), ("collector", 4318)):
            container = containers[name]
            self.assertEqual(container["command"], ["python3", "-u", f"/fixture/{name}.py"])
            self.assertEqual(container["ports"][0]["containerPort"], port)
            self.assertTrue(container["volumeMounts"][0]["readOnly"])
            self.assertEqual(container["readinessProbe"]["httpGet"], {"path": "/ready", "port": port})
        self.assertEqual(pod["spec"]["volumes"][0]["configMap"]["name"], NAME)
        service = self.by_kind["Service"]["spec"]
        self.assertEqual(service["selector"], {"m15-run": NAME})
        self.assertEqual({p["name"]: (p["port"], p["targetPort"]) for p in service["ports"]},
                         {"fixture": (8080, 8080), "otlp": (4318, 4318)})

    def test_harness_and_scoped_agent(self):
        spec = self.by_kind["Harness"]["spec"]
        self.assertEqual(spec["kagent"], {})
        self.assertEqual(spec["substrate"], {
            "snapshotPolicy": {"location": "s3://ate-snapshots/kagent/"},
            "workerPoolRef": {"name": "kagent-default"}})
        self.assertEqual({e["name"]: e["value"] for e in spec["env"]}, {
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"http://{NAME}.kagent.svc.cluster.local:4318/v1/traces",
            "OTEL_EXPORTER_OTLP_TRACES_PROTOCOL": "http/protobuf",
            "OTEL_TRACES_EXPORTER": "otlp", "OTEL_BSP_SCHEDULE_DELAY": "200"})
        agent = self.by_kind["Agent"]["spec"]
        self.assertEqual(agent["harnessRef"], {"name": NAME})
        template = agent["template"]["inline"]
        self.assertEqual(template["modelConfig"], {"name": NAME})
        self.assertEqual(template["tools"], [{"mcp": {"server": {
            "kind": "RemoteMCPServer", "name": NAME}, "tools": ["lookup_release"]}}])

    def test_endpoints_and_auth_match_fixture(self):
        url = f"http://{NAME}.kagent.svc.cluster.local:8080"
        model = self.by_kind["ModelConfig"]["spec"]
        self.assertEqual(model["openAI"]["baseUrl"], url + "/v1")
        self.assertEqual(model["apiKeySecret"], NAME)
        self.assertEqual(model["apiKeySecretKey"], "OPENAI_API_KEY")
        self.assertEqual(self.by_kind["Secret"]["stringData"]["OPENAI_API_KEY"], "synthetic-only")
        mcp = self.by_kind["RemoteMCPServer"]["spec"]
        self.assertEqual(mcp["url"], url + "/mcp")
        self.assertEqual(mcp["protocol"], "STREAMABLE_HTTP")
        self.assertNotIn("headersFrom", mcp)

    def test_script_defaults_and_independent_injection(self):
        directory = PATH.parent
        self.assertEqual(module.resources(NAME, collector_code="injected")[0]["data"]["fixture.py"],
                         (directory / "fixture.py").read_text())
        if (directory / "collector.py").exists():
            self.assertEqual(module.resources(NAME, fixture_code="injected")[0]["data"]["collector.py"],
                             (directory / "collector.py").read_text())
        else:
            with self.assertRaises(FileNotFoundError):
                module.resources(NAME)


if __name__ == "__main__":
    unittest.main()
