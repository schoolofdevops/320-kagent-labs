"""Contracts for the M13 managed delegation resources."""
import importlib.util
import unittest
from pathlib import Path


PATH = Path(__file__).resolve().parents[2] / "platform/m13/managed/resources.py"
spec = importlib.util.spec_from_file_location("m13_resources", PATH)


class ResourceTests(unittest.TestCase):
    def test_rpc_does_not_use_inherited_proxy(self):
        import sys
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from unittest.mock import patch
        sys.path.insert(0, str(PATH.parent))
        runner_spec = importlib.util.spec_from_file_location("m13_run_proxy", PATH.parent / "run.py")
        module = importlib.util.module_from_spec(runner_spec)
        runner_spec.loader.exec_module(module)
        hits = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass
            def do_POST(self):
                hits.append(self.path)
                body = self.rfile.read(int(self.headers["Content-Length"]))
                import json
                request = json.loads(body)
                response = json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": {}}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)
        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            import urllib.request
            from urllib.error import URLError
            with patch.dict("os.environ", {"http_proxy": "http://127.0.0.1:1", "no_proxy": ""}), \
                    patch.object(urllib.request, "_opener", None):
                try:
                    result = module.rpc(server.server_port, "agent", "user", "GetTask", {})
                except URLError:
                    self.fail("loopback request used inherited proxy")
                self.assertEqual(result, {})
            self.assertEqual(hits, ["/agents/kagent/agent"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_rpc_rejects_redirects(self):
        import sys
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from urllib.error import HTTPError
        sys.path.insert(0, str(PATH.parent))
        runner_spec = importlib.util.spec_from_file_location("m13_run_redirect", PATH.parent / "run.py")
        module = importlib.util.module_from_spec(runner_spec)
        runner_spec.loader.exec_module(module)
        reached = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass
            def do_POST(self):
                reached.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/redirected")
                self.end_headers()
            def do_GET(self):
                reached.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{}')
        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            try:
                module.rpc(server.server_port, "agent", "user", "GetTask", {"id": "id"})
            except HTTPError as error:
                self.assertEqual(error.code, 302)
            except ValueError:
                self.fail("followed redirect instead of rejecting it")
            else:
                self.fail("redirect was accepted")
            self.assertEqual(reached, ["/agents/kagent/agent"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_fixture_and_distinct_mcp_principals(self):
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        import inspect
        self.assertIn("code", inspect.signature(module.resources).parameters)
        objects = module.resources("m13-0123456789abcdef", "fixture source")
        config = next(o for o in objects if o["kind"] == "ConfigMap")
        self.assertEqual(config["data"]["fixture.py"], "fixture source")
        servers = [o for o in objects if o["kind"] == "RemoteMCPServer"]
        self.assertEqual({o["spec"]["headersFrom"][0]["value"] for o in servers}, {"parent", "remote"})
        self.assertEqual(len([o for o in objects if o["kind"] == "Agent"]), 2)

    def test_runner_correlates_current_task_and_guards_uid(self):
        runner_path = PATH.parent / "run.py"
        self.assertTrue(runner_path.exists(), "runner missing")
        runner_spec = importlib.util.spec_from_file_location("m13_run", runner_path)
        import sys
        sys.path.insert(0, str(PATH.parent))
        module = importlib.util.module_from_spec(runner_spec)
        runner_spec.loader.exec_module(module)
        task = {"id": "task", "contextId": "session", "status": {"state": "TASK_STATE_COMPLETED"}}
        self.assertEqual(module.validate_task(task, "session")["id"], "task")
        with self.assertRaises(ValueError):
            module.validate_task(task, "other")
        with self.assertRaises(ValueError):
            module.delete_options({"metadata": {"name": "x", "namespace": "kagent",
                                  "uid": "changed", "labels": {"m13-run": "run"}}}, "run", "x", "original")

    def test_shared_reviewer_uses_same_namespace_template_not_agent_ref(self):
        self.assertTrue(PATH.exists(), "managed resource definitions are missing")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        objects = module.resources("m13-0123456789abcdef")
        parent = next(o for o in objects if o["kind"] == "Agent" and o["metadata"]["name"].endswith("-parent"))
        binding = parent["spec"]["template"]["inline"]["tools"][0]["subAgent"]
        self.assertEqual(binding, {"name": "reviewer", "description": "Review a release",
                                   "templateRef": {"name": "m13-0123456789abcdef-reviewer"}})
        template = next(o for o in objects if o["kind"] == "AgentTemplate")
        self.assertEqual(template["metadata"]["namespace"], parent["metadata"]["namespace"])
        self.assertEqual(template["metadata"]["name"], binding["templateRef"]["name"])


if __name__ == "__main__":
    unittest.main()
