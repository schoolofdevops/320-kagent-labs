import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch


PATH = Path(__file__).resolve().parents[1] / "platform" / "m17" / "resources.py"


class ResourcesTest(unittest.TestCase):
    def test_resource_generator_exists(self):
        self.assertTrue(PATH.is_file(), "resources.py must provide the manifest generator")

    def test_manifests(self):
        if not PATH.is_file():
            self.skipTest("manifest generator not implemented yet")
        spec = importlib.util.spec_from_file_location("m17_resources", PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        scripts = {"policy.py": "# policy fixture\n", "workload.py": "# workload fixture\n"}
        original = Path.read_text

        def read_text(path, *args, **kwargs):
            if path.name in scripts:
                return scripts[path.name]
            return original(path, *args, **kwargs)

        with patch.object(Path, "read_text", read_text):
            manifests = list(module.objects("test-ns", "owner-123"))
        indexed = {(item["kind"], item["metadata"]["name"]): item for item in manifests}
        self.assertEqual(len(manifests), len(indexed))
        for item in manifests:
            self.assertEqual(item["metadata"]["namespace"], "test-ns")
            self.assertEqual(item["metadata"]["annotations"]["m17.owner"], "owner-123")
        configs = [item for item in manifests if item["kind"] == "ConfigMap"]
        script_maps = [item for item in configs if item.get("data") == scripts]
        self.assertEqual(len(script_maps), 1)
        script_map = script_maps[0]["metadata"]["name"]
        for team, release in (("checkout", "checkout-42"), ("payments", "payments-17")):
            self.assertEqual(indexed["ConfigMap", f"{team}-release"]["data"]["release"], release)
            for role in ("actor", "tool"):
                name = f"{team}-{role}"
                self.assertIn(("ServiceAccount", name), indexed)
                pod = indexed["Pod", name]
                self.assertEqual(pod["spec"]["serviceAccountName"], name)
                container = pod["spec"]["containers"][0]
                self.assertEqual(container["image"], "python:3.12.10-alpine")
                security = {**pod["spec"].get("securityContext", {}), **container.get("securityContext", {})}
                self.assertTrue(security.get("runAsNonRoot"))
                self.assertNotEqual(security.get("runAsUser"), 0)
                self.assertEqual({x["name"]: x["value"] for x in container["env"]}["TEAM"], team)
                self.assertEqual({x["name"]: x["value"] for x in container["env"]}["NAMESPACE"], "test-ns")
                volume = next((v for v in pod["spec"].get("volumes", []) if v.get("configMap", {}).get("name") == script_map), None)
                self.assertIsNotNone(volume, f"{name} must mount the scripts ConfigMap")
                self.assertIn({"name": volume["name"], "mountPath": "/app"}, container["volumeMounts"])
                if role == "actor":
                    self.assertFalse(pod["spec"].get("automountServiceAccountToken", True))
                    self.assertIn("sleep", " ".join(container.get("command", []) + container.get("args", [])))
                else:
                    self.assertTrue(pod["spec"].get("automountServiceAccountToken", True))
                    self.assertEqual(container["command"], ["python", "-B", "/app/workload.py", "serve"])
                    self.assertEqual(container["readinessProbe"]["httpGet"], {"path": "/health", "port": 8080})
            role = indexed["Role", f"{team}-tool"]
            self.assertEqual(role["rules"], [{"apiGroups": [""], "resources": ["configmaps"], "resourceNames": [f"{team}-release"], "verbs": ["get"]}])
            binding = indexed["RoleBinding", f"{team}-tool"]
            self.assertEqual(binding["roleRef"], {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": f"{team}-tool"})
            self.assertEqual(binding["subjects"], [{"kind": "ServiceAccount", "name": f"{team}-tool", "namespace": "test-ns"}])
            service = indexed["Service", f"{team}-tool"]
            self.assertEqual(service["spec"]["ports"][0]["port"], 8080)
            labels = indexed["Pod", f"{team}-tool"]["metadata"]["labels"]
            self.assertTrue(service["spec"]["selector"].items() <= labels.items())


if __name__ == "__main__":
    unittest.main()
