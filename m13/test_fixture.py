import json
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "platform/m13/fixture.py"


class FixtureTest(unittest.TestCase):
    def test_owned_reset_is_repeatable_and_scoped(self):
        spec = importlib.util.spec_from_file_location("fixture", SCRIPT)
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        with tempfile.TemporaryDirectory() as root:
            a = fixture.init_state(Path(root))
            b = fixture.init_state(Path(root))
            c = fixture.init_state(Path(root))
            fixture.coordinate("approve", a, "release-operator")
            control = (a / "release.json").read_bytes()
            with mock.patch.object(fixture, "request", side_effect=RuntimeError("failed before persistence")):
                with self.assertRaises(RuntimeError):
                    fixture.coordinate("withhold", b, "parent")
            fixture.reset_state(b)
            fixture.reset_state(b)
            fixture.coordinate("withhold", c, "parent")
            (c / "release.json").unlink()  # interruption after deletion
            fixture.reset_state(c)
            fixture.reset_state(c)
            self.assertEqual((a / "release.json").read_bytes(), control)
            self.assertTrue((b / ".m13-owned").is_file())
            self.assertTrue((c / ".m13-owned").is_file())
            with self.assertRaises(ValueError):
                fixture.reset_state(Path(root))
            link = Path(root) / "link"
            link.symlink_to(a, target_is_directory=True)
            with self.assertRaises(ValueError):
                fixture.reset_state(link)

    def test_completed_withhold_rejected_and_replay_uses_no_services(self):
        spec = importlib.util.spec_from_file_location("fixture", SCRIPT)
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        with tempfile.TemporaryDirectory() as root:
            state = fixture.init_state(Path(root))
            fixture.coordinate("approve", state, "release-operator")
            before = (state / "release.json").read_bytes()
            with mock.patch.object(fixture, "serve", side_effect=AssertionError("service called")):
                with self.assertRaisesRegex(ValueError, "completed"):
                    fixture.coordinate("withhold", state, "parent")
                replay = fixture.coordinate("approve", state, "release-operator")
            self.assertEqual((state / "release.json").read_bytes(), before)
            self.assertEqual((replay["decision"], replay["approved_by"]), ("approve", "release-operator"))

    def test_python_minimum_diagnostic(self):
        spec = importlib.util.spec_from_file_location("fixture", SCRIPT)
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        with self.assertRaisesRegex(RuntimeError, "Python 3.9"):
            fixture.check_python((3, 8))
        fixture.check_python((3, 9))

    def test_proxy_and_redirect_are_never_followed(self):
        spec = importlib.util.spec_from_file_location("fixture", SCRIPT)
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        hits = []
        class Sentinel(fixture.Handler):
            def do_GET(self):
                hits.append(self.path)
                self.reply(200, {})
            do_POST = do_GET
        class Redirect(fixture.Handler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", sentinel + "/leak")
                self.end_headers()
        with tempfile.TemporaryDirectory() as root, fixture.serve(Sentinel) as sentinel:
            with mock.patch.dict(os.environ, {"http_proxy": sentinel, "HTTP_PROXY": sentinel,
                                              "no_proxy": "", "NO_PROXY": ""}):
                state = fixture.init_state(Path(root))
                fixture.coordinate("withhold", state, "parent")
                fixture.coordinate("approve", state, "release-operator")
                with fixture.serve(Redirect) as redirect:
                    with self.assertRaisesRegex(ValueError, "redirect"):
                        fixture.request(redirect, "parent-grant")
        self.assertEqual(hits, [])

    def test_invalid_evidence_fails_closed(self):
        spec = importlib.util.spec_from_file_location("fixture", SCRIPT)
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        original = fixture.request
        for fault in ("shared_status", "shared_principal", "shared_record",
                      "denial", "remote_status", "remote_principal", "remote_record", "test"):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                state = fixture.init_state(Path(directory))
                def faulty(url, *args, **kwargs):
                    status, body = original(url, *args, **kwargs)
                    if "/shared/" in url and "slow=1" not in url:
                        if fault == "shared_status": status = 500
                        if fault == "shared_principal": body["principal"] = "intruder"
                        if fault == "shared_record": body["record"]["release"] = "other"
                    elif "/remote/" in url and args[0] == "parent-grant":
                        if fault == "denial": status = 200
                    elif "/a2a/" in url:
                        if fault == "remote_status": status = 500
                        if fault == "remote_principal": body["lookup"]["principal"] = "intruder"
                        if fault == "remote_record": body["lookup"]["record"]["release"] = "other"
                        if fault == "test": body["test"] = "failed"
                    return status, body
                with mock.patch.object(fixture, "request", side_effect=faulty):
                    with self.assertRaises((RuntimeError, ValueError, KeyError)):
                        fixture.coordinate("approve", state, "release-operator")
                self.assertFalse((state / "release.json").exists())

    def test_unrelated_file_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "release.json"
            original = '{"record":{"release":"release-42","status":"candidate","updates":0},"completed":false}\n'
            path.write_text(original)
            result = subprocess.run([sys.executable, str(SCRIPT), "approve", "--state", directory,
                                     "--actor", "release-operator"], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(path.read_text(), original)

    def test_replay_returns_persisted_decision_and_actor(self):
        with tempfile.TemporaryDirectory() as directory:
            spec = importlib.util.spec_from_file_location("fixture", SCRIPT)
            fixture = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(fixture)
            state = fixture.init_state(Path(directory))
            command = [sys.executable, str(SCRIPT), "approve", "--state", str(state),
                       "--actor", "release-operator"]
            subprocess.run(command, check=True, capture_output=True)
            replay = json.loads(subprocess.run(command, check=True, capture_output=True).stdout)
            self.assertEqual(replay["decision"], "approve")
            self.assertEqual(replay["approved_by"], "release-operator")

    def test_remote_reviewer_rejects_non_candidate(self):
        spec = importlib.util.spec_from_file_location("fixture", SCRIPT)
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        with fixture.serve(fixture.lookup_handler(
            {"release": "release-42", "status": "rejected", "updates": 0}
        )) as lookup:
            with fixture.serve(fixture.remote_handler(lookup)) as remote:
                _, result = fixture.request(remote + "/a2a/review", "parent-grant",
                                            {"record": "release-42"})
        self.assertEqual(result["test"], "failed")

    def test_staged_decision_and_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            spec = importlib.util.spec_from_file_location("fixture", SCRIPT)
            fixture = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(fixture)
            state = fixture.init_state(Path(directory))
            def run(stage, actor="release-operator"):
                result = subprocess.run(
                    [sys.executable, str(SCRIPT), stage, "--state", str(state),
                     "--actor", actor],
                    check=True, text=True, capture_output=True,
                )
                return json.loads(result.stdout)

            withheld = run("withhold")
            self.assertEqual(withheld["record"]["updates"], 0)
            self.assertEqual(withheld["shared_principal"], "parent")
            self.assertEqual(withheld["remote_principal"], "remote-reviewer")
            self.assertEqual(withheld["wrong_caller"], 403)
            self.assertEqual(withheld["read_attempts"], 2)
            approved = run("approve")
            self.assertEqual(approved["record"]["updates"], 1)
            self.assertEqual(approved["approved_by"], "release-operator")
            replay = run("approve")
            self.assertTrue(replay["replayed"])
            self.assertEqual(replay["record"]["updates"], 1)

    def test_parent_cannot_approve(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "approve", "--state", directory,
                 "--actor", "parent"], text=True, capture_output=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("separate release-operator", result.stderr)


if __name__ == "__main__":
    unittest.main()
