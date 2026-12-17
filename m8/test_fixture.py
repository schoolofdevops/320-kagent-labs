import importlib.util
import json
import threading
import unittest
import urllib.request
from pathlib import Path

FIXTURE = Path(__file__).resolve().parents[1] / "platform" / "m8" / "messages_fixture.py"


class FixtureTest(unittest.TestCase):
    def test_messages_returns_only_fixed_patch_over_sse(self):
        self.assertTrue(FIXTURE.is_file(), "messages fixture is missing")
        spec = importlib.util.spec_from_file_location("fixture", FIXTURE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        server = module.make_server(0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/v1/messages"
        req = urllib.request.Request(url, data=json.dumps({"stream": True, "messages": [
            {"role": "user", "content": "marker-for-fixture"}]}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=3) as response:
            body = response.read().decode()
        self.assertIn("event: message_start", body)
        self.assertIn("--- a/reviewer.py", body)
        self.assertIn("event: message_stop", body)
        self.assertIn("marker-for-fixture", json.dumps(getattr(server, "last_payload", {})))


if __name__ == "__main__":
    unittest.main()
