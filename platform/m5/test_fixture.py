import json
import os
import subprocess
import sys
import time
import unittest
import urllib.request
from pathlib import Path


class FixtureTest(unittest.TestCase):
    def test_ollama_chat_response(self):
        fixture = Path(__file__).with_name("fixture.py")
        self.assertTrue(fixture.exists(), "fixture.py is missing")
        proc = subprocess.Popen([sys.executable, str(fixture)], env={**os.environ, "PORT": "18991", "DELAY": "0"})
        try:
            for _ in range(50):
                try:
                    req = urllib.request.Request("http://127.0.0.1:18991/api/chat", data=b'{"model":"fixture","messages":[],"stream":true}', headers={"Content-Type": "application/json"})
                    with urllib.request.urlopen(req, timeout=1) as response:
                        result = json.loads(response.read())
                    break
                except OSError:
                    time.sleep(0.1)
            else:
                self.fail("fixture did not start")
            self.assertEqual(result["message"]["content"], "M5_FIXTURE_OK")
            self.assertTrue(result["done"])
        finally:
            proc.terminate()
            proc.wait()


if __name__ == "__main__":
    unittest.main()
