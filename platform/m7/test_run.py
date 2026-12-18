import os
import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

RUN = Path(__file__).with_name("run.sh")


class GuardTest(unittest.TestCase):
    def test_missing_arguments_rejected(self):
        p = subprocess.run(["bash", str(RUN)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)
        self.assertIn("disposable", p.stderr)

    def test_non_kind_context_rejected_before_tools(self):
        p = subprocess.run(["bash", str(RUN), __file__, "production", "disposable"],
                           env={"PATH": "/usr/bin:/bin", "HOME": os.path.expanduser("~")},
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)
        self.assertIn("disposable", p.stderr)

    def test_existing_agent_stops_before_mutations(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            evidence = root / "evidence"
            evidence.mkdir()
            kubeconfig = root / "kubeconfig"
            kubeconfig.write_text("fixture")
            (bin_dir / "kind").write_text(
                '#!/bin/sh\nif [ "$1" = get ] && [ "$2" = clusters ]; then echo lab; '
                'else echo fixture; fi\n')
            (bin_dir / "kubectl").write_text(
                '#!/bin/sh\ncase " $* " in\n'
                '*" config view "*) echo https://127.0.0.1:1234;;\n'
                '*" get namespace "*) echo uid-123;;\n'
                '*" ate get "*) echo fixture;;\n'
                '*" get agent/m7-reviewer "*) echo agent.api.kagent.dev/m7-reviewer;;\n'
                '*) echo "$*" >> "$HOME/mutations"; exit 1;;\nesac\n')
            for executable in bin_dir.iterdir():
                executable.chmod(0o755)
            env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": d,
                   "AGENTHUB_EVIDENCE_DIR": str(evidence)}
            p = subprocess.run(["bash", str(RUN), str(kubeconfig), "kind-lab", "disposable"],
                               env=env, capture_output=True, text=True)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("Refusing existing", p.stderr)
            self.assertFalse((root / "mutations").exists())

    def test_mutex_rejects_an_overlapping_run(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            holder = root / "holder.sh"
            holder.write_text('printf ready > "$HOME/ready"\nread -r line\n')
            env = {"HOME": d, "PATH": os.environ["PATH"]}
            mutex = RUN.with_name("mutex.py")
            p = subprocess.Popen(["python3", str(mutex), "test-cluster", str(holder)],
                                 env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                for _ in range(100):
                    if (root / "ready").exists():
                        break
                    time.sleep(0.02)
                self.assertTrue((root / "ready").exists())
                other = subprocess.run(["python3", str(mutex), "test-cluster", str(holder)],
                                       env=env, capture_output=True, text=True, timeout=5)
                self.assertNotEqual(other.returncode, 0)
                self.assertIn("mutex unavailable", other.stderr)
            finally:
                p.communicate("done\n", timeout=5)

    def test_unknown_session_retains_lock_without_deleting(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            binaries = root / "bin"
            binaries.mkdir()
            evidence = root / "evidence"
            evidence.mkdir()
            kubeconfig = root / "kubeconfig"
            kubeconfig.write_text("fixture")
            token = "a" * 32
            (evidence / "target.json").write_text(json.dumps({
                "context": "kind-lab", "server": "https://127.0.0.1:1234",
                "uid": "uid-123", "token": token}))
            (evidence / "session-requested").touch()
            (binaries / "kind").write_text(
                '#!/bin/sh\nif [ "$2" = clusters ]; then echo lab; else echo fixture; fi\n')
            (binaries / "kubectl").write_text(
                '#!/bin/sh\ncase " $* " in\n'
                '*" config view "*) echo https://127.0.0.1:1234;;\n'
                '*" get namespace "*) echo uid-123;;\n'
                '*" get configmap m7-run-lock "*) echo aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa;;\n'
                '*) echo "$*" >> "$HOME/mutations"; exit 1;;\nesac\n')
            for executable in binaries.iterdir():
                executable.chmod(0o755)
            env = {"PATH": f"{binaries}:{os.environ['PATH']}", "HOME": d,
                   "AGENTHUB_EVIDENCE_DIR": str(evidence)}
            p = subprocess.run(["bash", str(RUN), str(kubeconfig), "kind-lab", "disposable", "recover"],
                               env=env, capture_output=True, text=True)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("Session creation outcome unknown", p.stderr)
            self.assertFalse((root / "mutations").exists())

    def recovery_with_lost_delete(self, read_error, agent="m7-reviewer"):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            binaries = root / "bin"
            binaries.mkdir()
            evidence = root / "evidence"
            evidence.mkdir()
            kubeconfig = root / "kubeconfig"
            kubeconfig.write_text("fixture")
            (evidence / "target.json").write_text(json.dumps({
                "context": "kind-lab", "server": "https://127.0.0.1:1234",
                "uid": "uid-123", "token": "a" * 32}))
            (evidence / "session-requested").touch()
            (evidence / "session.json").write_text(json.dumps({"session": {
                "id": "01a2846f-0113-72d8-bab7-77d9a4604b69", "creator": "admin@kagent.dev",
                "agent": {"ref": {"name": agent, "namespace": "kagent"}}}}))
            (binaries / "kind").write_text(
                '#!/bin/sh\nif [ "$2" = clusters ]; then echo lab; else echo fixture; fi\n')
            (binaries / "kubectl").write_text(
                '#!/bin/sh\ncase " $* " in\n'
                '*" config view "*) echo https://127.0.0.1:1234;;\n'
                '*" get namespace "*) echo uid-123;;\n'
                '*" get configmap m7-run-lock "*) echo aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa;;\n'
                '*" port-forward "*) echo "Forwarding from 127.0.0.1:18087 -> 8083"; exec sleep 30;;\n'
                '*" delete configmap m7-run-lock "*) echo deleted >> "$HOME/mutations";;\n'
                '*) echo "unexpected: $*" >&2; exit 1;;\nesac\n')
            (binaries / "kagent").write_text(
                '#!/bin/sh\ncase " $* " in\n'
                '*" session delete "*) echo "rpc error: code = NotFound desc = Session not found" >&2; exit 1;;\n'
                '*" session get "*) echo read >> "$HOME/reads"; echo "$READ_ERROR" >&2; exit 1;;\n'
                '*) exit 1;;\nesac\n')
            for executable in binaries.iterdir():
                executable.chmod(0o755)
            env = {"PATH": f"{binaries}:{os.environ['PATH']}", "HOME": d,
                   "AGENTHUB_EVIDENCE_DIR": str(evidence), "READ_ERROR": read_error}
            p = subprocess.run(["bash", str(RUN), str(kubeconfig), "kind-lab", "disposable", "recover"],
                               env=env, capture_output=True, text=True, timeout=15)
            deleted = evidence / "deleted.json"
            return p.returncode, p.stderr, (root / "reads").exists(), (root / "mutations").exists(), deleted.read_text() if deleted.exists() else ""

    def test_lost_delete_response_reconciles_known_absent_session(self):
        code, err, read, deleted_lock, response = self.recovery_with_lost_delete(
            "rpc error: code = NotFound desc = Session not found")
        self.assertEqual(code, 0, err)
        self.assertTrue(read)
        self.assertTrue(deleted_lock)
        self.assertEqual(response, "")

    def test_lost_delete_response_does_not_accept_transport_failure(self):
        code, err, read, deleted_lock, _ = self.recovery_with_lost_delete(
            "rpc error: code = Unavailable desc = transport failure")
        self.assertNotEqual(code, 0)
        self.assertTrue(read)
        self.assertFalse(deleted_lock)

    def test_recovery_refuses_session_from_another_agent(self):
        code, err, read, deleted_lock, _ = self.recovery_with_lost_delete(
            "rpc error: code = NotFound desc = Session not found", agent="other")
        self.assertNotEqual(code, 0)
        self.assertIn("Session creation outcome unknown", err)
        self.assertFalse(read)
        self.assertFalse(deleted_lock)


if __name__ == "__main__":
    unittest.main()
