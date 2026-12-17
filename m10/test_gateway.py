import http.client
import importlib.util
import json
import pathlib
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
FILE = ROOT / "platform/m10/gateway.py"


class GatewayTest(unittest.TestCase):
    def test_gateway_readiness_checks_upstream_receivers(self):
        spec = importlib.util.spec_from_file_location("gateway", FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        first = module.make_receiver(("127.0.0.1", 0), "test")
        second = module.make_receiver(("127.0.0.1", 0), "test")
        proxy = module.make_gateway(("127.0.0.1", 0), "127.0.0.1", first.server_port, denied_port=second.server_port)
        for server in (first, second, proxy):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        conn = http.client.HTTPConnection("127.0.0.1", proxy.server_port)
        conn.request("GET", "/ready")
        response = conn.getresponse()
        response.read()
        self.assertEqual(response.status, 200)
        second.shutdown()
        second.server_close()
        conn = http.client.HTTPConnection("127.0.0.1", proxy.server_port)
        conn.request("GET", "/ready")
        response = conn.getresponse()
        response.read()
        self.assertEqual(response.status, 503)

    def test_sanitized_event_path_ignores_query_without_leaking_it(self):
        spec = importlib.util.spec_from_file_location("gateway", FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(hasattr(module, "safe_path"), "path sanitizer missing")
        self.assertEqual(module.safe_path("/v1/messages?secret=redacted"), "/v1/messages")

    def test_fixture_has_entry_point_for_pod(self):
        spec = importlib.util.spec_from_file_location("gateway", FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(hasattr(module, "serve_fixture"), "Pod fixture entry point missing")

    def test_gateway_denies_second_upstream_without_contact_and_recovers(self):
        spec = importlib.util.spec_from_file_location("gateway", FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        import inspect
        self.assertIn("denied_port", inspect.signature(module.make_gateway).parameters,
                      "gateway destination allowlist not implemented")
        first = module.make_receiver(("127.0.0.1", 0), "synthetic-key")
        second = module.make_receiver(("127.0.0.1", 0), "synthetic-key")
        proxy = module.make_gateway(("127.0.0.1", 0), "127.0.0.1",
                                    first.server_port, denied_port=second.server_port)
        for server in (first, second, proxy):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        def post(port, path):
            conn = http.client.HTTPConnection("127.0.0.1", port)
            conn.request("POST", path, "{}", {"x-api-key": "synthetic-key"})
            response = conn.getresponse()
            response.read()
            return response.status
        self.assertEqual(post(second.server_port, "/v1/messages"), 200)
        second.events.clear()
        self.assertEqual(post(proxy.server_port, "/denied/v1/messages"), 403)
        self.assertEqual(second.events, [])
        self.assertEqual(proxy.events[-1], {"path": "/denied/v1/messages", "forwarded": False,
                                            "destination": "second"})
        self.assertEqual(post(proxy.server_port, "/v1/messages"), 200)

    def test_gateway_forwards_to_receiver_and_returns_status(self):
        self.assertTrue(FILE.exists(), "M10 gateway fixture is not implemented")
        spec = importlib.util.spec_from_file_location("gateway", FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(hasattr(module, "make_gateway"), "forwarding gateway is not implemented")
        receiver = module.make_receiver(("127.0.0.1", 0), "synthetic-key")
        proxy = module.make_gateway(("127.0.0.1", 0), "127.0.0.1", receiver.server_port)
        for server in (receiver, proxy):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        conn = http.client.HTTPConnection("127.0.0.1", proxy.server_port)
        conn.request("POST", "/v1/messages", "{}", {"x-api-key": "synthetic-key"})
        response = conn.getresponse()
        body = response.read().decode()
        self.assertEqual(response.status, 200)
        self.assertIn("event: message_stop", body)
        self.assertEqual(proxy.events, [{"path": "/v1/messages", "forwarded": True}])
        self.assertEqual(receiver.events, [{"path": "/v1/messages", "credential_valid": True}])

    def test_receiver_records_only_boolean_credential_and_rejects_bad_key(self):
        self.assertTrue(FILE.exists(), "M10 gateway fixture is not implemented")
        spec = importlib.util.spec_from_file_location("gateway", FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        receiver = module.make_receiver(("127.0.0.1", 0), "synthetic-key")
        thread = threading.Thread(target=receiver.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(receiver.server_close)
        self.addCleanup(receiver.shutdown)
        conn = http.client.HTTPConnection("127.0.0.1", receiver.server_port)
        conn.request("POST", "/v1/messages", "{}", {"x-api-key": "incorrect"})
        response = conn.getresponse()
        response.read()
        self.assertEqual(response.status, 401)
        self.assertEqual(receiver.events, [{"path": "/v1/messages", "credential_valid": False}])
        self.assertNotIn("incorrect", json.dumps(receiver.events))


if __name__ == "__main__":
    unittest.main()
