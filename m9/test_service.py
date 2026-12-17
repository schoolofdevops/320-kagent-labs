import importlib.util
import pathlib
import unittest
import http.client
import json
import threading
import subprocess
import sys
import socket

path = pathlib.Path(__file__).resolve().parents[1] / "platform/m9/service.py"
spec = importlib.util.spec_from_file_location("service", path)
try:
    service = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(service)
except FileNotFoundError:
    service = None


class ServiceTests(unittest.TestCase):
    def test_authorization_is_distinct_from_empty(self):
        self.assertIsNotNone(service, "MCP service implementation is missing")
        self.assertEqual(service.lookup("read-alpha", "alpha")["status"], "found")
        self.assertEqual(service.lookup("read-alpha", "missing")["status"], "empty")
        self.assertEqual(service.lookup("read-alpha", "beta")["status"], "denied")
        self.assertEqual(service.lookup("read-beta", "beta")["status"], "found")
        self.assertEqual(service.lookup("wrong", "alpha")["status"], "denied")

    def test_mcp_methods(self):
        self.assertIsNotNone(service, "MCP service implementation is missing")
        init = service.dispatch({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                 "params": {"protocolVersion": "2025-06-18"}}, "read-alpha")
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
        listing = service.dispatch({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, "read-alpha")
        self.assertEqual(listing["result"]["tools"][0]["name"], "release_lookup")
        call = service.dispatch({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                 "params": {"name": "release_lookup", "arguments": {"release": "alpha"}}},
                                "read-alpha")
        self.assertEqual(call["result"]["structuredContent"]["status"], "found")

    def test_malformed_arguments_are_rejected(self):
        call = service.dispatch({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                 "params": {"name": "release_lookup", "arguments": {}}},
                                "read-alpha")
        self.assertEqual(call.get("error", {}).get("code"), -32602)
        for arguments in ({"release": []}, {"release": 7}, "bad", {"release": "x", "extra": 1}):
            call = service.dispatch({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                     "params": {"name": "release_lookup", "arguments": arguments}},
                                    "read-alpha")
            self.assertEqual(call.get("error", {}).get("code"), -32602)

    def test_receipt_correlates_denied_call_without_capability(self):
        self.assertTrue(hasattr(service, "receipt"), "receipt formatter missing")
        result = service.receipt("abc123", {"status": "denied", "release": "beta"})
        self.assertEqual(result, "receipt id=abc123 release=beta status=denied")
        self.assertNotIn("read-alpha", result)

    def test_http_guards(self):
        server = service.HTTPServer(("127.0.0.1", 0), service.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        try:
            payload = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
            conn.request("POST", "/mcp", payload, {"Origin": "https://evil.example",
                         "Authorization": "Bearer read-alpha", "MCP-Protocol-Version": "2025-06-18"})
            response = conn.getresponse()
            response.read()
            self.assertEqual(response.status, 403)
            conn.request("POST", "/mcp", payload, {"Authorization": "Bearer unknown",
                         "MCP-Protocol-Version": "2025-06-18"})
            response = conn.getresponse()
            response.read()
            self.assertEqual(response.status, 401)
            conn.request("POST", "/mcp", payload, {"Authorization": "Bearer read-alpha",
                         "MCP-Protocol-Version": "2025-06-18"})
            response = conn.getresponse()
            self.assertEqual((response.status, response.read()), (202, b""))
            conn.request("GET", "/mcp")
            response = conn.getresponse()
            response.read()
            self.assertEqual(response.status, 405)
        finally:
            conn.close()
            server.shutdown()
            server.server_close()
            thread.join()

    def test_client_classifies_http_and_success(self):
        server = service.HTTPServer(("127.0.0.1", 0), service.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        client = str(path.parent / "client.py")
        try:
            base = "http://127.0.0.1:" + str(server.server_port)
            hit = subprocess.run([sys.executable, client, base + "/mcp", "alpha"],
                                 text=True, capture_output=True, timeout=10)
            self.assertEqual(hit.returncode, 0, hit.stdout + hit.stderr)
            self.assertIn("status=found", hit.stdout)
            missing = subprocess.run([sys.executable, client, base + "/missing", "alpha"],
                                     text=True, capture_output=True, timeout=10)
            self.assertIn("HTTP error: 404", missing.stdout)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_client_rejects_stream_and_jsonrpc_error(self):
        class Alternate(service.Handler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream" if self.path == "/stream"
                                 else "application/json")
                self.end_headers()
                self.wfile.write(b'{"jsonrpc":"2.0","id":1,"error":{"code":-32600,"message":"bad"}}')
        server = service.HTTPServer(("127.0.0.1", 0), Alternate)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = str(path.parent / "client.py")
            base = "http://127.0.0.1:" + str(server.server_port)
            for endpoint, expected in (("/stream", "protocol error: unsupported response content type"),
                                       ("/error", "protocol error: JSON-RPC error")):
                result = subprocess.run([sys.executable, client, base + endpoint, "alpha"],
                                        text=True, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 4)
                self.assertIn(expected, result.stdout)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_client_classifies_connection_failure(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        result = subprocess.run([sys.executable, str(path.parent / "client.py"),
                                 f"http://127.0.0.1:{port}/mcp", "alpha"],
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertIn("endpoint unreachable:", result.stdout)


if __name__ == "__main__":
    unittest.main()
