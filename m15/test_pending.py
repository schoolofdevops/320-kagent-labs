import importlib.util
import json
import sys
import tempfile
import unittest
import io
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

PLATFORM = Path(__file__).resolve().parents[1] / "platform" / "m15"
sys.path.insert(0, str(PLATFORM))
spec = importlib.util.spec_from_file_location("pending", PLATFORM / "pending.py")
pending = importlib.util.module_from_spec(spec)


class PendingTests(unittest.TestCase):
    def setUp(self):
        spec.loader.exec_module(pending)

    def test_preview_displays_checked_proof_and_comparison(self):
        name = "m15-0123456789abcdef"
        request = "11111111-1111-4111-8111-111111111111"
        state = {"target": {"run": name}, "pending": {"type": "session", "request": request}}
        item = {"id": "sid", "agent": {"uid": "agent-uid", "ref": {"name": name, "namespace": "kagent"}}, "request": request}
        stream = io.StringIO()
        with redirect_stdout(stream):
            pending.print_preview_proof(state, item)
        text = stream.getvalue()
        self.assertIn(name + "-11111111111141118111111111111111@example.invalid", text)
        self.assertIn("agent-uid", text)
        self.assertIn("Agent name: " + name, text)
        self.assertIn(request, text)
        self.assertIn("journal", text.lower())
        self.assertIn("not authentication", text.lower())
        marker = "a" * 64
        stream = io.StringIO()
        with redirect_stdout(stream):
            pending.print_preview_proof({"pending": {"type": "object", "marker": marker, "kind": "Secret", "name": name}}, {"uid": "uid"})
        self.assertIn(marker, stream.getvalue())
        self.assertIn("kind: Secret", stream.getvalue())
        self.assertIn("name: " + name, stream.getvalue())
        self.assertIn("journal", stream.getvalue().lower())

    def test_preview_and_exact_confirmation(self):
        spec.loader.exec_module(pending)
        state = {"target": {}, "objects": [], "sessions": [],
                 "pending": {"type": "object", "kind": "Secret", "name": "run"}}
        item = {"kind": "Secret", "name": "run", "uid": "uid"}
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            path = out / "journal.json"
            path.write_text(json.dumps(state))
            before = path.read_bytes()
            pending.record(out, state, item, None)
            self.assertEqual(path.read_bytes(), before)
            with self.assertRaises(ValueError):
                pending.record(out, state, item, "wrong")
            self.assertEqual(path.read_bytes(), before)
            pending.record(out, state, item, "uid", runner_stopped=True)
            result = json.loads(path.read_text())
            self.assertEqual(result["objects"], [item])
            self.assertIsNone(result["pending"])

    def test_owned_object_identity_checks(self):
        spec.loader.exec_module(pending)
        name = "m15-0123456789abcdef"
        state = {"target": {"run": name}}
        obj = {"kind": "Secret", "metadata": {"name": name, "namespace": "kagent",
               "uid": "uid", "labels": {"m15-run": name}}}
        with patch.object(pending.runtime, "command", return_value=json.dumps(obj)):
            self.assertEqual(pending.find_object([], state, "Secret", "uid")["uid"], "uid")
            with self.assertRaises(ValueError):
                pending.find_object([], state, "Secret", "different")
        obj["metadata"]["labels"] = {}
        with patch.object(pending.runtime, "command", return_value=json.dumps(obj)):
            with self.assertRaises(ValueError):
                pending.find_object([], state, "Secret")

    def test_pending_object_requires_exact_creation_marker(self):
        name = "m15-0123456789abcdef"
        marker = "a" * 64
        state = {"target": {"run": name}, "pending": {"type": "object",
                 "kind": "Secret", "name": name, "marker": marker}}
        obj = {"kind": "Secret", "metadata": {"name": name, "namespace": "kagent",
               "uid": "uid", "labels": {"m15-run": name},
               "annotations": {"agenthub.example.invalid/m15-create": marker}}}
        with patch.object(pending.runtime, "command", return_value=json.dumps(obj)):
            self.assertEqual(pending.find_object([], state, "Secret", marker=marker)["uid"], "uid")
        obj["metadata"]["annotations"]["agenthub.example.invalid/m15-create"] = "b" * 64
        with patch.object(pending.runtime, "command", return_value=json.dumps(obj)):
            with self.assertRaises(ValueError):
                pending.find_object([], state, "Secret", marker=marker)

    def test_changed_journal_is_not_overwritten(self):
        spec.loader.exec_module(pending)
        state = {"target": {}, "objects": [], "sessions": [],
                 "pending": {"type": "object", "kind": "Secret", "name": "run"}}
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            path = out / "journal.json"
            path.write_text('{"changed": true}')
            with self.assertRaises(ValueError):
                pending.record(out, state, {"kind": "Secret", "name": "run", "uid": "uid"}, "uid", runner_stopped=True)
            self.assertEqual(json.loads(path.read_text()), {"changed": True})

    def test_confirmation_requires_runner_stopped(self):
        state = {"target": {}, "objects": [], "sessions": [],
                 "pending": {"type": "object", "kind": "Secret", "name": "run"}}
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            (out / "journal.json").write_text(json.dumps(state))
            with self.assertRaises(ValueError):
                pending.record(out, state, {"uid": "uid"}, "uid", runner_stopped=False)

    def test_session_confirmation_requires_matching_request_proof(self):
        request = "11111111-1111-4111-8111-111111111111"
        state = {"target": {}, "objects": [], "sessions": [],
                 "pending": {"type": "session", "request": request}}
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            path = out / "journal.json"
            path.write_text(json.dumps(state))
            before = path.read_bytes()
            with self.assertRaises(ValueError):
                pending.record(out, state, {"id": "sid", "request": "wrong"}, "sid", runner_stopped=True)
            self.assertEqual(path.read_bytes(), before)
            item = {"id": "sid", "request": request}
            pending.record(out, state, item, "sid", runner_stopped=True)
            self.assertEqual(json.loads(path.read_text())["sessions"], [item])

    def test_cluster_comparison_rejects_server_and_uid_mismatch(self):
        for values in (["a", "b"], ["a", "a", "uid1", "uid2"]):
            with self.subTest(values=values), patch.object(pending.runtime, "command", side_effect=values):
                with self.assertRaises(ValueError):
                    pending.verify_cluster(["caller"], ["kind"])

    def test_session_selection_rejects_ambiguity_pagination_and_wrong_owner(self):
        sid = "11111111-1111-1111-1111-111111111111"
        other = "22222222-2222-2222-2222-222222222222"
        name = "m15-0123456789abcdef"
        request = "11111111-1111-4111-8111-111111111111"
        user = name + "-11111111111141118111111111111111@example.invalid"
        state = {"target": {"run": name, "user": name + "@example.invalid"},
                 "pending": {"type": "session", "request": request},
                 "objects": [{"kind": "Agent", "uid": "agent"}], "sessions": []}
        identity = {"ref": {"name": name, "namespace": "kagent"}, "uid": "agent"}
        api = ["api"]
        def response(listing, session):
            return [json.dumps(listing), json.dumps({"session": session})]
        good = {"id": sid, "agent": identity, "creator": user}
        with patch.object(pending.runtime, "command", side_effect=response({"sessions": [{"id": sid}], "page": {}}, good)):
            self.assertEqual(pending.select_session(api, state)["id"], sid)
        for listing in ({"sessions": [], "page": {}}, {"sessions": [{"id": sid}, {"id": other}], "page": {}},
                        {"sessions": [{"id": sid}], "page": {"nextPageToken": "next"}},
                        {"sessions": [{"id": sid}]}, {"page": {}},
                        {"sessions": [{"id": sid}], "page": {"unknown": "x"}},
                        {"sessions": [{"id": sid}], "page": None}):
            with self.subTest(listing=listing), patch.object(pending.runtime, "command", return_value=json.dumps(listing)):
                with self.assertRaises(ValueError):
                    pending.select_session(api, state)
        wrong = {"id": sid, "agent": dict(identity, uid="wrong")}
        with patch.object(pending.runtime, "command", side_effect=response({"sessions": [{"id": sid}], "page": {}}, wrong)):
            with self.assertRaises(ValueError):
                pending.select_session(api, state)
        wrong_ref = {"id": sid, "agent": {"ref": {"name": "other", "namespace": "kagent"}, "uid": "agent"}}
        with patch.object(pending.runtime, "command", side_effect=response({"sessions": [{"id": sid}], "page": {}}, wrong_ref)):
            with self.assertRaises(ValueError):
                pending.select_session(api, state)
        for creator in (None, "other@example.invalid", {"id": state["target"]["user"]}):
            wrong_creator = dict(good, creator=creator)
            with self.subTest(creator=creator), patch.object(
                    pending.runtime, "command",
                    side_effect=response({"sessions": [{"id": sid}], "page": {}}, wrong_creator)):
                with self.assertRaises(ValueError):
                    pending.select_session(api, state)
        with patch.object(pending.runtime, "command", return_value=json.dumps({"sessions": [{"id": sid}], "page": {}})):
            with self.assertRaises(ValueError):
                pending.select_session(api, dict(state, sessions=[{"id": sid}]))

    def test_session_queries_include_run_user(self):
        name = "m15-0123456789abcdef"
        request = "11111111-1111-4111-8111-111111111111"
        state = {"target": {"run": name, "user": name + "@example.invalid"},
                 "pending": {"type": "session", "request": request},
                 "objects": [{"kind": "Agent", "uid": "agent"}], "sessions": []}
        class Forward:
            stdout = __import__("io").BytesIO()
            def terminate(self): pass
            def wait(self, timeout): pass
        seen = []
        def choose(api, supplied):
            seen.extend(api)
            return {"id": "candidate"}
        with patch.object(pending.subprocess, "Popen", return_value=Forward()), \
             patch.object(pending.select, "select", return_value=([1], [], [])), \
             patch.object(pending.os, "read", return_value=b"Forwarding from 127.0.0.1:18118 "), \
             patch.object(pending, "select_session", side_effect=choose):
            # BytesIO has no file descriptor, replace the readiness stream.
            with patch.object(Forward.stdout, "fileno", return_value=1):
                pending.find_session([], 18118, state)
        self.assertEqual(seen[seen.index("--user-id") + 1],
                         name + "-11111111111141118111111111111111@example.invalid")

    def test_confirmations_serialize_and_second_rejects_stale_state(self):
        import multiprocessing
        state = {"target": {}, "objects": [], "sessions": [],
                 "pending": {"type": "object", "kind": "Secret", "name": "run"}}
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            (out / "journal.json").write_text(json.dumps(state))
            # Two independently launched interpreters start with the same snapshot.
            script = """import json,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import pending
out=Path(sys.argv[2])
state=json.loads(sys.argv[3])
try:
 pending.record(out,state,{"kind":"Secret","name":"run","uid":"uid"},"uid",runner_stopped=True)
 print("ok")
except ValueError:
 print("stale")
"""
            import subprocess
            processes = [subprocess.Popen([sys.executable, "-c", script, str(PLATFORM), directory, json.dumps(state)],
                                          stdout=subprocess.PIPE, text=True) for _ in range(2)]
            self.assertEqual(sorted(p.communicate(timeout=10)[0].strip() for p in processes), ["ok", "stale"])


if __name__ == "__main__":
    unittest.main()
