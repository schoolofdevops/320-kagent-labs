import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "platform" / "m14"
sys.path.insert(0, str(ROOT))
SPEC = importlib.util.spec_from_file_location("m14_recover", ROOT / "recover.py")
recover = importlib.util.module_from_spec(SPEC)
if SPEC.loader and (ROOT / "recover.py").exists():
    SPEC.loader.exec_module(recover)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)
        self.name = "m14-0123456789abcdef"
        self.target = {"run": self.name, "user": self.name + "@example.invalid",
                       "context": "kind-agenthub-test", "clusterUID": "cluster-uid",
                       "anchor": str(self.out / "anchor.json")}
        self.anchor = {"run": "m12-0123456789abcdef",
                       "user": "m12-0123456789abcdef@example.invalid",
                       "context": self.target["context"], "clusterUID": "cluster-uid"}
        (self.out / "anchor.json").write_text(json.dumps(self.anchor))
        self.state = {"target": self.target, "pending": None,
                      "objects": [{"kind": "Agent", "name": self.name, "uid": "agent-uid"},
                                  {"kind": "ConfigMap", "name": self.name, "uid": "cm-uid"}],
                      "sessions": []}

    def write(self):
        (self.out / "journal.json").write_text(json.dumps(self.state))

    def test_partial_cleanup_and_repeat_do_not_send(self):
        self.write()
        calls = []
        def command(args, data=None, timeout=120):
            calls.append(args)
            if "get" in args:
                return ""
            return ""
        with patch.object(recover.runtime, "command", side_effect=command):
            recover.cleanup(self.out, [], 18106, self.target)
            recover.cleanup(self.out, [], 18106, self.target)
        self.assertEqual(json.loads((self.out / "journal.json").read_text())["objects"], [])
        self.assertFalse(any("send" in a or "create" in a for a in calls))

    def test_active_checkpoint_and_pending_refused(self):
        self.write()
        (self.out / "checkpoint-active.json").touch()
        with self.assertRaises(ValueError):
            recover.load_state(self.out, self.target)
        (self.out / "checkpoint-active.json").unlink()
        self.state["pending"] = {"type": "session"}
        self.write()
        with self.assertRaises(ValueError):
            recover.load_state(self.out, self.target)

    def test_anchor_and_changed_uid_refused(self):
        with self.assertRaises(ValueError):
            recover.verify_anchor(self.target, self.out / "other", "cluster-uid")
        with self.assertRaises(ValueError):
            recover.verify_anchor(self.target, self.out / "anchor.json", "changed")

    def test_failed_tool_does_not_clear_journal(self):
        self.write()
        with patch.object(recover.runtime, "command", side_effect=RuntimeError("failed")):
            with self.assertRaises(RuntimeError):
                recover.cleanup(self.out, [], 18106, self.target)
        self.assertEqual(json.loads((self.out / "journal.json").read_text()), self.state)

    def test_changed_object_uid_refuses_delete(self):
        self.write()
        changed = {"metadata": {"name": self.name, "namespace": "kagent",
                                "uid": "replacement", "labels": {"m14-run": self.name}}}
        with patch.object(recover.runtime, "command", return_value=json.dumps(changed)) as command:
            with self.assertRaises(ValueError):
                recover.cleanup(self.out, [], 18106, self.target)
        self.assertFalse(any("delete" in c.args[0] for c in command.call_args_list))
        self.assertEqual(json.loads((self.out / "journal.json").read_text()), self.state)

    def test_session_absence_is_saved_before_object_failure(self):
        sid = "01234567-89ab-cdef-0123-456789abcdef"
        self.state["sessions"] = [{"id": sid, "agent": {
            "ref": {"name": self.name, "namespace": "kagent"}, "uid": "agent-uid"}}]
        self.write()
        result = unittest.mock.Mock(returncode=1, stderr="Error: get Session: rpc error: code = NotFound desc = Session not found")
        with patch.object(recover.runtime.subprocess, "run", return_value=result), \
             patch.object(recover.runtime, "command", side_effect=RuntimeError("failed")):
            with self.assertRaises(RuntimeError):
                recover.cleanup(self.out, [], 18106, self.target)
        self.assertEqual(json.loads((self.out / "journal.json").read_text())["sessions"], [])

    def test_session_reference_must_match_agent_uid(self):
        self.state["sessions"] = [{"id": "01234567-89ab-cdef-0123-456789abcdef",
                                  "agent": {"ref": {"name": self.name, "namespace": "kagent"},
                                            "uid": "wrong"}}]
        self.write()
        with self.assertRaises(ValueError):
            recover.load_state(self.out, self.target)

    def checkpoint_session(self):
        sid = "01234567-89ab-cdef-0123-456789abcdef"
        self.state["sessions"] = [{"id": sid, "agent": {
            "ref": {"name": self.name, "namespace": "kagent"}, "uid": "agent-uid"}}]
        self.write()
        (self.out / "checkpoint-active.json").touch()
        return sid

    def test_known_checkpoint_resumes_before_cleanup_and_repeat(self):
        sid = self.checkpoint_session()
        events = []
        def resume(instance):
            events.append(("resume", list(instance.sessions)))
            (self.out / "checkpoint-active.json").unlink()
        def cleanup(instance):
            events.append(("cleanup", list(instance.sessions)))
        module = types.SimpleNamespace(resume=resume)
        with patch.dict(sys.modules, {"resume_boundary": module}), \
             patch.object(recover.runtime.ManagedRuntime, "cleanup", cleanup):
            recover.cleanup(self.out, [], 18106, self.target, owned_forward=True)
            recover.cleanup(self.out, [], 18106, self.target, owned_forward=True)
        self.assertEqual(events, [("resume", [sid]), ("cleanup", [sid]), ("cleanup", [sid])])

    def test_checkpoint_requires_owned_forward(self):
        self.checkpoint_session()
        with patch.object(recover.runtime.ManagedRuntime, "cleanup") as cleanup:
            with self.assertRaises(ValueError):
                recover.cleanup(self.out, [], 18106, self.target)
        cleanup.assert_not_called()

    def test_unknown_checkpoint_refusal_preserves_journal(self):
        self.checkpoint_session()
        module = types.SimpleNamespace(resume=unittest.mock.Mock(side_effect=ValueError("unknown")))
        with patch.dict(sys.modules, {"resume_boundary": module}), \
             patch.object(recover.runtime.ManagedRuntime, "cleanup") as cleanup:
            with self.assertRaises(ValueError):
                recover.cleanup(self.out, [], 18106, self.target, owned_forward=True)
        cleanup.assert_not_called()
        self.assertTrue((self.out / "checkpoint-active.json").exists())
        self.assertEqual(json.loads((self.out / "journal.json").read_text()), self.state)

    def test_resume_must_remove_guard_before_cleanup(self):
        self.checkpoint_session()
        module = types.SimpleNamespace(resume=lambda instance: None)
        with patch.dict(sys.modules, {"resume_boundary": module}), \
             patch.object(recover.runtime.ManagedRuntime, "cleanup") as cleanup:
            with self.assertRaises(ValueError):
                recover.cleanup(self.out, [], 18106, self.target, owned_forward=True)
        cleanup.assert_not_called()

    def test_missing_resume_helper_fails_closed(self):
        self.checkpoint_session()
        with patch.dict(sys.modules, {"resume_boundary": None}), \
             patch.object(recover.runtime.ManagedRuntime, "cleanup") as cleanup:
            with self.assertRaises(ValueError):
                recover.cleanup(self.out, [], 18106, self.target, owned_forward=True)
        cleanup.assert_not_called()
        self.assertTrue((self.out / "checkpoint-active.json").exists())

    def test_real_helper_rejects_unrecognized_checkpoint_without_cleanup(self):
        self.checkpoint_session()
        (self.out / "checkpoint-active.json").write_text("{}")
        (self.out / "checkpoint.json").write_text("{}")
        with patch.object(recover.runtime.ManagedRuntime, "cleanup") as cleanup:
            with self.assertRaises(ValueError):
                recover.cleanup(self.out, [], 18106, self.target, owned_forward=True)
        cleanup.assert_not_called()
        self.assertTrue((self.out / "checkpoint-active.json").exists())


if __name__ == "__main__":
    unittest.main()
