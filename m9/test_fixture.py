import importlib.util
import pathlib
import unittest
import os
import tempfile
from unittest import mock

path = pathlib.Path(__file__).resolve().parents[1] / "platform/m9/fixture.py"
spec = importlib.util.spec_from_file_location("fixture", path)
try:
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
except FileNotFoundError:
    fixture = None


class FixtureTests(unittest.TestCase):
    def test_pods_are_separate_nonroot_without_tokens(self):
        self.assertIsNotNone(fixture, "fixture implementation is missing")
        objects = fixture.objects("m9-test")
        pods = [o for o in objects if o["kind"] == "Pod"]
        self.assertEqual(len(pods), 2)
        self.assertEqual({p["spec"]["serviceAccountName"] for p in pods},
                         {"workspace", "lookup"})
        for pod in pods:
            self.assertFalse(pod["spec"]["automountServiceAccountToken"])
            self.assertTrue(pod["spec"]["securityContext"]["runAsNonRoot"])
            self.assertNotEqual(pod["spec"]["securityContext"]["runAsUser"], 0)
            self.assertNotEqual(pod["spec"]["securityContext"].get("runAsGroup", 0), 0)

    def test_cleanup_refuses_wrong_uid(self):
        self.assertIsNotNone(fixture, "fixture implementation is missing")
        self.assertFalse(fixture.same_uid({"metadata": {"uid": "other"}}, "owned"))
        self.assertTrue(fixture.same_uid({"metadata": {"uid": "owned"}}, "owned"))

    def test_context_names_and_state_guards(self):
        self.assertTrue(hasattr(fixture, "valid_context"), "context validator missing")
        self.assertTrue(fixture.valid_context("kind-agenthub-abc123"))
        self.assertTrue(fixture.valid_context("kind-agenthub-m2-696ef7f3"))
        self.assertFalse(fixture.valid_context("kind-agenthub-other-cluster"))
        self.assertTrue(hasattr(fixture, "valid_state"), "state validator missing")
        self.assertTrue(fixture.valid_state({"namespace": "m9-012345abcdef",
                                            "uid": "123", "cluster_uid": "cluster",
                                            "context": "kind-agenthub-abc123"}))
        self.assertFalse(fixture.valid_state({"namespace": "m9-012345abcdef",
                                             "uid": "123", "context": "kind-agenthub-abc123"}))
        self.assertFalse(fixture.valid_state({"namespace": "kube-system",
                                             "uid": "123", "context": "kind-agenthub-abc123"}))
        self.assertTrue(hasattr(fixture, "same_cluster"), "cluster verifier missing")
        one = {"server": "https://127.0.0.1:123", "certificate-authority-data": "ca"}
        self.assertTrue(fixture.same_cluster(one, one, "uid", "uid"))
        self.assertFalse(fixture.same_cluster(one, one, "uid", "other"))
        self.assertFalse(fixture.same_cluster(one, dict(one, server="https://other"), "uid", "uid"))

    def test_kind_generated_context_identity_with_fake_tools(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / "kubeconfig").write_text("fixture")
            kind = root / "kind"
            kind.write_text("#!/bin/sh\nprintf 'fixture'\n")
            kubectl = root / "kubectl"
            kubectl.write_text("""#!/usr/bin/env python3
import json, os, sys
a=sys.argv
if "current-context" in a: print(os.environ["M9_CONTEXT"])
elif "view" in a: print(json.dumps({"clusters":[{"cluster":{"server":"https://local", "certificate-authority-data":"ca"}}]}))
elif "kube-system" in a: print(json.dumps({"metadata":{"uid": "different" if os.environ.get("BAD_UID") and a[2] != os.environ["KUBECONFIG"] else "uid"}}))
""")
            kind.chmod(0o755)
            kubectl.chmod(0o755)
            values = {"PATH": directory + os.pathsep + os.environ["PATH"],
                      "KUBECONFIG": str(root / "kubeconfig")}
            with mock.patch.dict(os.environ, values):
                for context in ("kind-agenthub-abc123", "kind-agenthub-m2-696ef7f3"):
                    with mock.patch.dict(os.environ, {"M9_CONTEXT": context}):
                        fixture.verify_cluster()
                        with mock.patch.dict(os.environ, {"BAD_UID": "1"}):
                            with self.assertRaises(SystemExit):
                                fixture.verify_cluster()

    def test_interrupted_reset_and_replacement_guard(self):
        with tempfile.TemporaryDirectory() as directory:
            state = pathlib.Path(directory) / "state.json"
            value = {"namespace": "m9-012345abcdef", "uid": "owned", "cluster_uid": "cluster",
                     "context": "kind-agenthub-abc123"}
            import json
            state.write_text(json.dumps(value))
            with mock.patch.object(fixture, "STATE", state), \
                 mock.patch.object(fixture, "verify_cluster", return_value="cluster") as verified, \
                 mock.patch.dict(os.environ, {"M9_CONTEXT": value["context"]}), \
                 mock.patch.object(fixture, "kubectl") as kubectl:
                kubectl.return_value.stdout = ""
                fixture.reset()
                self.assertFalse(state.exists())
                kubectl.return_value.stdout = json.dumps({"metadata": {"uid": "fresh"}})
                with mock.patch.object(fixture, "objects", return_value=[]):
                    fixture.setup()
                self.assertEqual(json.loads(state.read_text())["uid"], "fresh")
                state.write_text(json.dumps(value))
                kubectl.return_value.stdout = json.dumps({"metadata": {"uid": "replacement"}})
                with self.assertRaises(SystemExit):
                    fixture.reset()
                self.assertTrue(state.exists())
                self.assertFalse(any("delete" in call.args for call in kubectl.call_args_list))
                kubectl.reset_mock()
                verified.return_value = "replacement-cluster"
                with self.assertRaises(SystemExit):
                    fixture.reset()
                kubectl.assert_not_called()


if __name__ == "__main__":
    unittest.main()
