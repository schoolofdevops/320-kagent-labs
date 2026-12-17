import importlib.util
import inspect
import hashlib
import tempfile
import json
import io
import contextlib
import sys
import types
from unittest.mock import patch
from pathlib import Path
import unittest

FILE = Path(__file__).resolve().parents[1] / "platform/m11/runner.py"
spec = importlib.util.spec_from_file_location("runner", FILE) if FILE.exists() else None
runner = importlib.util.module_from_spec(spec) if spec else None
if spec:
    spec.loader.exec_module(runner)


class RunnerTests(unittest.TestCase):
    def test_skill_marker_first_appearance_requires_matching_successful_result(self):
        self.assertIn("tool_id", inspect.signature(runner.require_skill_observation).parameters)
        before = {"skill_body": False, "tool_results": []}
        good = {"skill_body": True, "tool_results": ["skill_a"]}
        runner.require_skill_observation([before, good], "skill_a")
        for events in ([before, {"skill_body": True, "tool_results": []}, good],
                       [before, {"skill_body": True, "tool_results": ["skill_b"]}, good],
                       [{"skill_body": False, "tool_results": ["skill_a"]}, good]):
            with self.assertRaises(ValueError):
                runner.require_skill_observation(events, "skill_a")

    def test_workspace_marker_first_appearance_requires_matching_result(self):
        before = {"current": True, "history": False, "workspace": False, "tool_results": []}
        good = dict(before, workspace=True, tool_results=["read_workspace"])
        runner.require_context([before, good], history=False)
        for ids in ([], ["skill_a"]):
            with self.assertRaises(ValueError):
                runner.require_context([before, dict(good, tool_results=ids), good], history=False)
        with self.assertRaises(ValueError):
            runner.require_context([dict(before, tool_results=["read_workspace"]), good], history=False)
    def test_core_reviews_use_distinct_sessions_and_resume_b(self):
        calls = []
        class Server:
            def __init__(self, *args):
                self.observations = []
            def serve_forever(self): pass
            def shutdown(self): pass
            def server_close(self): pass
        server = Server()
        def event(tool, content, error=False):
            return json.dumps({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": tool, "content": content, "is_error": error}]}}) + "\n"
        def invoke(prompt, session=None):
            calls.append((prompt, session))
            if prompt.startswith("REVIEW-"):
                letter = prompt[7].lower()
                server.observations.extend([{"skill_body": False, "tool_results": []},
                                            {"skill_body": True, "tool_results": ["skill_" + letter]}])
                output = json.dumps({"type": "system", "subtype": "init", "session_id": letter}) + "\n"
                output += event("skill_" + letter, "Launching skill")
                output += event("read_" + letter, "REPO-A-PASS" if letter == "a" else "REPO-B-FAIL READ-FORBIDDEN")
                if letter == "b":
                    output += event("read_forbidden", "EACCES: permission denied, open '/tmp/repos/forbidden/secret.txt'", True)
                return output
            server.observations.extend([{"history": True, "current": True, "workspace": False, "tool_results": []},
                                        {"history": True, "current": True, "workspace": True, "tool_results": ["read_workspace"]}])
            return event("read_workspace", "WORKSPACE-M11")
        fake_fixture = types.SimpleNamespace(Handler=object())
        with patch.dict(sys.modules, {"fixture": fake_fixture}), \
             patch.object(runner, "ThreadingHTTPServer", return_value=server), \
             patch.object(runner, "verify_skill"), patch.object(runner, "require_forbidden"), \
             patch.object(runner.os, "geteuid", return_value=65534), patch.object(runner, "invoke", side_effect=invoke), \
             contextlib.redirect_stdout(io.StringIO()):
            runner.run("core")
        self.assertEqual(calls, [("REVIEW-A", None), ("REVIEW-B HISTORY-M11", None),
                                 ("CURRENT-M11 READ-WORKSPACE", "b")])
    def test_fresh_context_transition_contract(self):
        before = {"current": True, "history": False, "workspace": False, "tool_results": []}
        after = {"current": True, "history": False, "workspace": True, "tool_results": ["read_workspace"]}
        self.assertEqual(runner.require_context([before, after], history=False), (before, after))
        for events in ([dict(before, history=True), after],
                       [dict(before, workspace=True), after], [before]):
            with self.assertRaises(ValueError):
                runner.require_context(events, history=False)

    def test_denial_excerpt_is_taken_from_tool_error_and_allowlisted(self):
        self.assertTrue(hasattr(runner, "denial_excerpt"), "denial excerpt missing")
        text = "EACCES: permission denied, open '/tmp/repos/forbidden/secret.txt'"
        self.assertEqual(runner.denial_excerpt(text), text)
        with self.assertRaises(ValueError):
            runner.denial_excerpt("permission denied: unrelated private data")

    def test_skill_body_transition_requires_absent_then_present(self):
        self.assertTrue(hasattr(runner, "require_skill_observation"))
        runner.require_skill_observation([{"skill_body": False, "tool_results": []},
                                          {"skill_body": True, "tool_results": ["skill_a"]}], "skill_a")
        with self.assertRaises(ValueError):
            runner.require_skill_observation([{"skill_body": True, "tool_results": []}], "skill_a")
        with self.assertRaises(ValueError):
            runner.require_skill_observation([{"skill_body": False, "tool_results": []}], "skill_a")

    def test_diagnostic_is_sanitized_and_actionable(self):
        self.assertTrue(hasattr(runner, "diagnostic"))
        self.assertEqual(runner.diagnostic(ValueError("skill body not observed in request")),
                         "skill body not observed in request")
        self.assertNotIn("secret", runner.diagnostic(ValueError("secret token leaked")))
    def test_forbidden_probe_rejects_readable_file(self):
        self.assertTrue(hasattr(runner, "require_forbidden"), "filesystem check missing")
        with tempfile.NamedTemporaryFile() as file:
            with self.assertRaises(ValueError):
                runner.require_forbidden(file.name)
    def test_context_transition_requires_workspace_only_after_read(self):
        self.assertTrue(hasattr(runner, "require_context"), "context validation missing")
        events = [
            {"current": True, "history": True, "workspace": False, "tool_results": []},
            {"current": True, "history": True, "workspace": True, "tool_results": ["read_workspace"]},
        ]
        runner.require_context(events, history=True)
        with self.assertRaises(ValueError):
            runner.require_context(events[:1], history=True)
        with self.assertRaises(ValueError):
            runner.require_context(events, history=False)
    def test_tool_result_requires_expected_content(self):
        self.assertTrue(hasattr(runner, "require_tool_result"), "tool result validation missing")
        event = '{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"read_a","content":"REPO-A-PASS"}]}}\n'
        runner.require_tool_result(event, "read_a", "REPO-A-PASS", False)
        with self.assertRaises(ValueError):
            runner.require_tool_result(event, "read_a", "REPO-B-FAIL", False)

    def test_tool_error_must_be_marked_as_error(self):
        self.assertTrue(hasattr(runner, "require_tool_result"), "tool result validation missing")
        event = '{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"read_forbidden","content":"Permission denied","is_error":true}]}}\n'
        runner.require_tool_result(event, "read_forbidden", "Permission denied", True)
        with self.assertRaises(ValueError):
            runner.require_tool_result(event, "read_forbidden", "Permission denied", False)
    def test_skill_has_matching_sha256_pin(self):
        root = FILE.parent
        pin = root / "skill.sha256"
        self.assertTrue(pin.exists(), "skill SHA-256 pin missing")
        self.assertEqual(pin.read_text().strip(),
                         hashlib.sha256((root / "plugin/skills/review/SKILL.md").read_bytes()).hexdigest())

    def test_session_is_taken_from_init_event(self):
        self.assertIsNotNone(runner, "native runner missing")
        raw = '{"type":"system","subtype":"init","session_id":"example"}\n'
        self.assertEqual(runner.session_id(raw), "example")

    def test_absent_session_is_an_error(self):
        self.assertIsNotNone(runner, "native runner missing")
        with self.assertRaises(ValueError):
            runner.session_id('{"type":"result"}\n')


if __name__ == "__main__":
    unittest.main()
