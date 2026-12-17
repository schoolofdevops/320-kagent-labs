import importlib.util
import pathlib
import sys
import unittest

FILE = pathlib.Path(__file__).resolve().parents[1] / "platform/m10/controls.py"
sys.path.insert(0, str(FILE.parent))


class ControlTest(unittest.TestCase):
    def test_m10_preflight_preserves_explicit_docker_host(self):
        preflight = FILE.parent / "preflight.sh"
        self.assertTrue(preflight.exists(), "M10 preflight missing")
        self.assertIn('DOCKER_HOST="$DOCKER_HOST"', preflight.read_text())

    def test_pod_identity_requires_one_ready_running_container(self):
        spec = importlib.util.spec_from_file_location("controls", FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(hasattr(module, "pod_identity"), "Pod identity check missing")
        pod = {"metadata": {"name": "pod-a", "uid": "uid-a"},
               "status": {"containerStatuses": [{"name": "fixture", "ready": True,
                                                   "containerID": "container-a"}]}}
        self.assertEqual(module.pod_identity({"items": [pod]}), ("pod-a", "uid-a", "container-a"))
        with self.assertRaises(ValueError):
            module.pod_identity({"items": [pod, pod]})
        pod["status"]["containerStatuses"][0]["ready"] = False
        with self.assertRaises(ValueError):
            module.pod_identity({"items": [pod]})

    def test_snapshot_rejects_container_restart_between_identity_reads(self):
        import json
        spec = importlib.util.spec_from_file_location("controls", FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        def pod(container):
            return json.dumps({"items": [{"metadata": {"name": "p", "uid": "u"},
                "status": {"containerStatuses": [{"name": "fixture", "ready": True, "containerID": container}]}}]})
        answers = iter([pod("one"), "", pod("two")])
        with self.assertRaises(ValueError):
            module.snapshot(lambda command: next(answers), [], "m10-test", ("p", "u", "one"))

    def test_recovery_requires_new_receiver_acceptance(self):
        spec = importlib.util.spec_from_file_location("controls", FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(hasattr(module, "recovery_proved"), "recovery check missing")
        old = [{"source": "receiver-allowed", "path": "/v1/messages", "credential_valid": True}]
        self.assertFalse(module.recovery_proved(old, old))
        self.assertTrue(module.recovery_proved(old, old + old))

    def test_refusal_requires_gateway_receipt_and_no_extra_receiver_event(self):
        self.assertTrue(FILE.exists(), "in-cluster control helper missing")
        spec = importlib.util.spec_from_file_location("controls", FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        before = [{"source": "receiver-denied", "credential_valid": True}]
        after = before + [{"source": "gateway", "path": "/denied/v1/messages",
                           "forwarded": False, "destination": "second"}]
        self.assertTrue(module.denial_proved(before, after))
        self.assertFalse(module.denial_proved(before, after + before))
        self.assertFalse(module.denial_proved(before, before))
        self.assertFalse(module.denial_proved(after, after))


if __name__ == "__main__":
    unittest.main()
