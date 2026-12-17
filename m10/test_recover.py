import importlib.util
import pathlib
import sys
import unittest
import os
import time

FILE = pathlib.Path(__file__).resolve().parents[1] / "platform/m10/recover.py"
sys.path.insert(0, str(FILE.parent))


class RecoveryTest(unittest.TestCase):
    def test_missing_receipt_definitive_notfound_recovers_only_matching_agent(self):
        import tempfile, json
        from unittest.mock import patch
        import recover
        name = "m10-0123456789abcdef"
        target = {"context": "kind-lab", "clusterUID": "cluster", "run": name}
        saved = {"id": "01a2854d-f9ff-75d1-943a-55c76eb4a04b",
                 "agent": {"ref": {"name": name, "namespace": "kagent"}, "uid": "agent-uid"}}
        agent = {"metadata": {"name": name, "namespace": "kagent", "uid": "agent-uid",
                              "labels": {"m10-run": name}}}
        kinds = ["ConfigMap", "Secret", "Service", "Deployment", "ModelConfig", "Agent"]
        class Result:
            def __init__(self, stdout="", returncode=0, stderr=""):
                self.stdout, self.returncode, self.stderr = stdout, returncode, stderr
        class Forward:
            stdout = None
            def terminate(self): pass
            def wait(self, timeout): return 0
        for error, cluster, agent_uid, succeeds in (
            ("rpc error: code = NotFound desc = Session not found", "cluster", "agent-uid", True),
            ("rpc error: code = PermissionDenied desc = NotFound", "cluster", "agent-uid", False),
            ("rpc error: code = Unavailable desc = offline", "cluster", "agent-uid", False),
            ("rpc error: code = NotFound desc = Session not found", "other", "agent-uid", False),
            ("rpc error: code = NotFound desc = Session not found", "cluster", "other", False),
        ):
            with self.subTest(error=error, cluster=cluster, agent_uid=agent_uid), tempfile.TemporaryDirectory() as directory:
                out = pathlib.Path(directory)
                config = out / "config"
                config.write_text("test")
                (out / "target.json").write_text(json.dumps(target))
                (out / "session.json").write_text(json.dumps({"session": saved}))
                (out / "owned.json").write_text(json.dumps([[k, "agent-uid" if k == "Agent" else k] for k in kinds]))
                live_agent = json.loads(json.dumps(agent))
                live_agent["metadata"]["uid"] = agent_uid
                commands = []
                agent_reads = []
                def run(command, **kwargs):
                    commands.append(command)
                    if "namespace" in command and "kube-system" in command:
                        return Result(cluster)
                    if command[0] == "kagent":
                        if kwargs.get("check"):
                            raise recover.subprocess.CalledProcessError(1, command, stderr=error)
                        return Result(returncode=1, stderr=error)
                    if "get" in command and "agent" in command:
                        agent_reads.append(True)
                        return Result(json.dumps(live_agent) if len(agent_reads) == 1 else "")
                    return Result()
                with patch.object(sys, "argv", ["recover.py", str(config), str(out)]), \
                     patch.object(recover.subprocess, "run", side_effect=run), \
                     patch.object(recover.subprocess, "Popen", return_value=Forward()), \
                     patch.object(recover, "wait_forward"):
                    if succeeds:
                        try:
                            recover.main()
                        except recover.subprocess.CalledProcessError:
                            self.fail("definitive NotFound should allow guarded recovery")
                        self.assertTrue((out / "recovery-receipt.json").exists())
                    else:
                        with self.assertRaises((ValueError, recover.subprocess.SubprocessError)):
                            recover.main()
                        self.assertFalse((out / "recovery-receipt.json").exists())
                self.assertFalse(any("invoke" in c for c in commands))
                self.assertFalse(any("delete" in c for c in commands))

    def test_partial_cleanup_resume_after_session_and_agent_absent_and_repeat(self):
        import tempfile, json
        from unittest.mock import patch
        import recover
        name = "m10-0123456789abcdef"
        target = {"context": "kind-lab", "clusterUID": "cluster", "run": name}
        saved = {"id": "01a2854d-f9ff-75d1-943a-55c76eb4a04b",
                 "agent": {"ref": {"name": name, "namespace": "kagent"}, "uid": "agent-uid"}}
        kinds = ["ConfigMap", "Secret", "Service", "Deployment", "ModelConfig", "Agent"]
        class Result:
            def __init__(self, stdout="", returncode=0, stderr=""):
                self.stdout, self.returncode, self.stderr = stdout, returncode, stderr
        class Forward:
            stdout = None
            def terminate(self): pass
            def wait(self, timeout): return 0
        commands = []
        def run(command, **kwargs):
            commands.append(command)
            if "namespace" in command and "kube-system" in command:
                return Result("cluster")
            if command[0] == "kagent":
                return Result(returncode=1, stderr="rpc error: code = NotFound desc = Session not found")
            return Result()
        with tempfile.TemporaryDirectory() as directory:
            out = pathlib.Path(directory)
            config = out / "config"
            config.write_text("test")
            (out / "target.json").write_text(json.dumps(target))
            (out / "session.json").write_text(json.dumps({"session": saved}))
            (out / "owned.json").write_text(json.dumps([[kind, "agent-uid" if kind == "Agent" else kind]
                                                         for kind in kinds]))
            (out / "recovery-receipt.json").write_text(json.dumps(
                {"target": target, "session": saved, "state": "RUNTIME_STATE_DELETED"}))
            with patch.object(sys, "argv", ["recover.py", str(config), str(out)]), \
                 patch.object(recover.subprocess, "run", side_effect=run), \
                 patch.object(recover.subprocess, "Popen", return_value=Forward()), \
                 patch.object(recover, "wait_forward"):
                recover.main()
                recover.main()
        self.assertFalse(any("delete" in command for command in commands))

    def test_runner_writes_recovery_receipt_only_after_verified_absence(self):
        import tempfile, json
        spec = importlib.util.spec_from_file_location("m10run", FILE.parent / "run.py")
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        self.assertTrue(hasattr(runner, "write_recovery_receipt"), "shared receipt writer missing")
        target = {"context": "kind-lab", "clusterUID": "cluster", "run": "m10-0123456789abcdef"}
        saved = {"id": "01a2854d-f9ff-75d1-943a-55c76eb4a04b",
                 "agent": {"ref": {"name": target["run"], "namespace": "kagent"}, "uid": "agent-uid"}}
        with tempfile.TemporaryDirectory() as directory:
            out = pathlib.Path(directory)
            with self.assertRaises(ValueError):
                runner.write_recovery_receipt(out, target, saved, "agent-uid", False)
            self.assertFalse((out / "recovery-receipt.json").exists())
            runner.write_recovery_receipt(out, target, saved, "agent-uid", True)
            receipt = json.loads((out / "recovery-receipt.json").read_text())
            import recover
            recover.validate_receipt(receipt, target, saved, "cluster", "agent-uid")
            self.assertIsNone(recover.owned_options("", target["run"], "agent-uid"))
            recover.validate_receipt(receipt, target, saved, "cluster", "agent-uid")
    def test_forward_wait_times_out_on_silent_open_pipe(self):
        spec = importlib.util.spec_from_file_location("recover", FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(hasattr(module, "wait_forward"), "bounded forward wait missing")
        read_fd, write_fd = os.pipe()
        try:
            with os.fdopen(read_fd) as stream:
                start = time.monotonic()
                with self.assertRaises(TimeoutError):
                    module.wait_forward(stream, 18090, timeout=0.05)
                self.assertLess(time.monotonic() - start, 1)
        finally:
            os.close(write_fd)

    def test_receipt_requires_saved_cluster_session_and_agent(self):
        spec = importlib.util.spec_from_file_location("recover", FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(hasattr(module, "validate_receipt"), "receipt guard missing")
        target = {"context": "kind-lab", "clusterUID": "cluster", "run": "m10-0123456789abcdef"}
        saved = {"id": "01a2854d-f9ff-75d1-943a-55c76eb4a04b",
                 "agent": {"ref": {"name": target["run"], "namespace": "kagent"}, "uid": "agent-uid"}}
        receipt = {"target": target, "session": saved, "state": "RUNTIME_STATE_DELETED"}
        module.validate_receipt(receipt, target, saved, "cluster", "agent-uid")
        with self.assertRaises(ValueError):
            module.validate_receipt(receipt, target, saved, "wrong", "agent-uid")
        with self.assertRaises(ValueError):
            module.validate_receipt(receipt, target, saved, "cluster", "wrong")
        forged = dict(receipt, state="RUNTIME_STATE_READY")
        with self.assertRaises(ValueError):
            module.validate_receipt(forged, target, saved, "cluster", "agent-uid")

    def test_resume_skips_absent_object_but_rejects_replacement_uid(self):
        spec = importlib.util.spec_from_file_location("recover", FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(hasattr(module, "owned_options"), "partial cleanup guard missing")
        name = "m10-0123456789abcdef"
        self.assertIsNone(module.owned_options("", name, "old-uid"))
        import json
        replacement = {"metadata": {"name": name, "namespace": "kagent", "uid": "new-uid",
                                    "labels": {"m10-run": name}}}
        with self.assertRaises(ValueError):
            module.owned_options(json.dumps(replacement), name, "old-uid")
    def test_validate_identity_rejects_foreign_session_or_agent(self):
        self.assertTrue(FILE.exists(), "recovery mode missing")
        spec = importlib.util.spec_from_file_location("recover", FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        name = "m10-0123456789abcdef"
        target = {"context": "kind-lab", "clusterUID": "cluster", "run": name}
        session = {"id": "01a2854d-f9ff-75d1-943a-55c76eb4a04b",
                   "agent": {"ref": {"name": name, "namespace": "kagent"}, "uid": "agent-uid"}}
        agent = {"metadata": {"name": name, "namespace": "kagent", "uid": "agent-uid",
                              "labels": {"m10-run": name}}}
        module.validate_identity(target, "cluster", session, session, agent, "agent-uid")
        with self.assertRaises(ValueError):
            module.validate_identity(target, "wrong", session, session, agent, "agent-uid")
        wrong = dict(session, agent={"ref": {"name": "another", "namespace": "kagent"}, "uid": "agent-uid"})
        with self.assertRaises(ValueError):
            module.validate_identity(target, "cluster", session, wrong, agent, "agent-uid")
        with self.assertRaises(ValueError):
            module.validate_identity(target, "cluster", session, session, agent, "wrong-uid")


if __name__ == "__main__":
    unittest.main()
